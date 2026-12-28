"""Exercise both MCP revisions through the real loopback HTTP server."""

from collections import deque
import http.client
import json
import os
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from mari import mcp
from play import PlayServer, ROOT


CURRENT = "2026-07-28"
LEGACY = "2025-11-25"
VERSION_HEADER = "MCP-Protocol-Version"
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
TOOL_NAMES = ["hear_the_knock", "sing_back", "let_her_in", "ask_for_hint", "look_at_the_horse"]


class McpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.server = PlayServer(0, Path(directory.name) / "mcp.sqlite3")
        cls.addClassCleanup(cls.server.server_close)
        thread = Thread(target=cls.server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 3)
        cls.addClassCleanup(cls.server.shutdown)
        cls.hints = json.loads((ROOT / "data" / "bank.json").read_text())["hints"]

    def request(self, method, path, *, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            data = response.read()
            if data and response.getheader("Content-Type", "").startswith("application/json"):
                data = json.loads(data)
            return response.status, data, response.headers
        finally:
            connection.close()

    def post(self, value=None, *, raw=None, headers=None):
        defaults = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        for key, value_override in (headers or {}).items():
            if value_override is None:
                defaults.pop(key, None)
            else:
                defaults[key] = value_override
        body = raw if raw is not None else json.dumps(value).encode("utf-8")
        return self.request("POST", "/mcp", body=body, headers=defaults)

    def rpc(self, method, params=None, *, request_id=7, version=CURRENT, headers=None):
        params = dict(params or {})
        rpc_headers = {}
        if version is not None:
            rpc_headers[VERSION_HEADER] = version
        if version and version != LEGACY:
            params.setdefault("_meta", {META_VERSION: version, META_CAPABILITIES: {}})
            rpc_headers["Mcp-Method"] = method
            if isinstance(params.get("name"), str):
                rpc_headers["Mcp-Name"] = params["name"]
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            message["id"] = request_id
        return self.post(message, headers={**rpc_headers, **(headers or {})})

    def initialize(self, requested):
        return self.rpc("initialize", {
            "protocolVersion": requested, "capabilities": {},
            "clientInfo": {"name": "test householder", "version": "1"},
        }, version=None, request_id="hello")

    def tool(self, name, arguments=None, *, error=False, version=CURRENT):
        status, payload, headers = self.rpc(
            "tools/call", {"name": name, "arguments": arguments or {}}, version=version,
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "application/json")
        self.assertEqual(payload["id"], 7)
        result = payload["result"]
        self.assertIs(result["isError"], error)
        self.assertEqual(result["content"][0]["type"], "text")
        self.assertTrue(result["content"][0]["text"])
        if version == CURRENT:
            self.assertEqual(result["resultType"], "complete")
        return result["structuredContent"]

    def sing(self, visit, line, *, error=False):
        return self.tool("sing_back", {
            "visit_id": visit["visit_id"], "line": line, "after": visit["after"],
        }, error=error)

    def test_knock_to_three_rhymes_and_a_win(self):
        before = self.tool("look_at_the_horse")
        visit = self.tool("hear_the_knock")
        self.assertEqual(len(visit["lines"]), 2)
        self.assertEqual(visit["after"], 2)
        self.assertIn("near rhymes", visit["rules"])
        used = set()
        for round_number, excuse in enumerate(
            ("We just painted the", "The landlord is allergic to", "My granddad hid behind a"), 1
        ):
            self.assertEqual(visit["round"], round_number)
            last_word = next(word for word in self.hints[visit["target"]] if word not in used)
            used.add(last_word)
            following = self.sing(visit, f"{excuse} {last_word}!")
            self.assertTrue(following["accepted"])
            self.assertGreater(following["after"], visit["after"])
            visit = following
        self.assertEqual(visit["outcome"], "turned_away")
        after = self.tool("look_at_the_horse")
        self.assertEqual(after, {**before, "wins": before["wins"] + 1})
        page = self.request("GET", "/api/horse")[1]
        self.assertEqual({key: page[key] for key in after}, after)

    def test_horse_matches_the_advertised_fields_and_a_full_day_is_a_tool_error(self):
        horse = self.tool("look_at_the_horse")
        fields = mcp.TOOLS["look_at_the_horse"]["outputSchema"]["anyOf"][0]
        self.assertEqual(set(horse), set(fields["required"]))
        with patch.object(self.server.store, "daily_visits", 0):
            closed = self.tool("hear_the_knock", error=True)
        self.assertEqual(closed["code"], "daily_visits")

    def test_wrong_rhyme_then_mari_comes_in(self):
        before = self.tool("look_at_the_horse")
        visit = self.tool("hear_the_knock")
        line = "Our pet plays the xylophone."
        mistake = self.sing(visit, line)
        self.assertFalse(mistake["accepted"])
        self.assertEqual(mistake["reason"], "no_rhyme")
        self.assertIsNone(mistake["outcome"])
        self.assertEqual(mistake["lines"], visit["lines"])
        self.assertGreater(mistake["after"], visit["after"])
        self.assertTrue(mistake["next_step"])
        result = self.sing(mistake, line)
        self.assertEqual(result["outcome"], "came_in")
        self.assertGreater(result["after"], mistake["after"])
        self.assertTrue(result["next_step"])
        horse = self.tool("look_at_the_horse")
        self.assertEqual(horse, {**before, "ornament_count": before["ornament_count"] + 1, "losses": before["losses"] + 1,
                                 "ornaments": [*before["ornaments"], result["award"]]})

    def test_let_her_in_and_retry_ended_visit(self):
        visit = self.tool("hear_the_knock")
        args = {"visit_id": visit["visit_id"], "after": visit["after"]}
        result = self.tool("let_her_in", args)
        self.assertEqual((result["outcome"], result["reason"]), ("came_in", "invited"))
        self.assertTrue(result["award"]["name"])
        self.assertEqual(self.tool("let_her_in", args, error=True)["code"], "stale_turn")
        error = self.tool("let_her_in", {**args, "after": result["after"]}, error=True)
        self.assertEqual(error["code"], "wrong_state")
        self.assertIn("hear_the_knock", error["next_step"])
        self.assertEqual(self.sing(visit, "We just scrubbed the floor!", error=True)["code"],
                         "wrong_state")

    def test_hint_and_invite_require_and_check_after(self):
        visit = self.tool("hear_the_knock")
        next_turn = self.sing(visit, "Too short")
        args = {"visit_id": visit["visit_id"]}
        for name in ("let_her_in", "ask_for_hint"):
            self.assertEqual(self.tool(name, args, error=True)["code"], "invalid_arguments")
            stale = self.tool(name, {**args, "after": visit["after"]}, error=True)
            self.assertEqual((stale["code"], stale["visit"]["after"]), ("stale_turn", next_turn["after"]))
        args["after"] = next_turn["after"]
        hint = self.tool("ask_for_hint", args)
        self.assertEqual(hint, {**args, "words": self.hints[visit["target"]]})
        self.assertEqual(self.tool("ask_for_hint", args), hint)
        self.assertEqual(self.tool("let_her_in", args)["outcome"], "came_in")

    def test_unknown_ending_gives_a_free_retry(self):
        visit = self.tool("hear_the_knock")
        retry = self.sing(visit, "Nobody can pronounce quuxzzxx.")
        self.assertEqual(retry["reason"], "unknown_word")
        self.assertGreater(retry["after"], visit["after"])
        self.assertIn("familiar", retry["next_step"])
        first_miss = self.sing(retry, "Too short")
        self.assertIsNone(first_miss["outcome"])

    def test_free_retry_limit_reports_misses_even_on_the_ending_turn(self):
        turn = self.tool("hear_the_knock")
        for _ in range(5):
            turn = self.sing(turn, "Nobody can pronounce quuxzzxx.")
        turn = self.sing(turn, "Nobody can pronounce quuxzzxx.")
        self.assertEqual(turn["reason"], "retry_limit")
        self.assertIn("five free retries", turn["next_step"])
        status, payload, _ = self.rpc("tools/call", {"name": "sing_back", "arguments": {
            "visit_id": turn["visit_id"], "after": turn["after"], "line": "Nobody can pronounce quuxzzxx.",
        }})
        self.assertEqual(status, 200)
        result = payload["result"]
        self.assertEqual(result["structuredContent"]["outcome"], "came_in")
        self.assertIn("counts as a miss", result["content"][0]["text"])

    def test_read_only_and_invalid_mcp_requests_do_not_spend_shared_post_slots(self):
        with patch.multiple(self.server, post_limit=2, posts=deque(), visit_posts={}, create=True):
            self.assertEqual(self.rpc("tools/list")[0], 200)
            self.tool("look_at_the_horse")
            self.tool("sing_back", {"after": True}, error=True)
            self.assertEqual(self.post(raw=b"{")[0], 400)
            self.assertEqual(self.request("POST", "/api/visits")[0], 201)
            visit = self.tool("hear_the_knock")
            self.assertEqual(self.tool("hear_the_knock", error=True)["code"], "post_limit")
            limit = self.sing(visit, "Too short", error=True)
            self.assertEqual(limit["code"], "post_limit")
            self.assertIn("seconds", limit["next_step"])
            self.tool("look_at_the_horse")
            self.assertEqual(self.request("POST", "/api/visits")[0], 429)

    def test_visit_post_limit_is_a_tool_error(self):
        with patch("play.VISIT_POST_LIMIT", 1, create=True):
            visit = self.tool("hear_the_knock")
            turn = self.sing(visit, "Too short")
            self.assertEqual(self.sing(turn, "Too short", error=True)["code"], "visit_post_limit")
            self.tool("hear_the_knock")

    def test_stale_after_can_recover_using_latest_visit(self):
        visit = self.tool("hear_the_knock")
        retry = self.sing(visit, "Too short")
        error = self.sing(visit, "Too short", error=True)
        self.assertEqual(error["code"], "stale_turn")
        self.assertEqual(error["visit"]["after"], retry["after"])
        self.assertEqual(error["visit"]["target"], retry["target"])
        self.assertTrue(error["next_step"])
        self.assertEqual(self.sing(error["visit"], "Too short")["outcome"], "came_in")

    def test_missing_visit_is_actionable(self):
        result = self.tool("let_her_in", {"visit_id": "missing", "after": 2}, error=True)
        self.assertEqual(result["code"], "visit_not_found")
        self.assertIn("hear_the_knock", result["next_step"])

    def test_current_discovery_and_tool_schemas(self):
        status, payload, headers = self.rpc("server/discover", request_id="discover")
        self.assertEqual((status, payload["id"]), (200, "discover"))
        result = payload["result"]
        self.assertEqual(result["supportedVersions"], [CURRENT, LEGACY])
        self.assertEqual(result["resultType"], "complete")
        self.assertEqual(result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"], "mari")
        self.assertIsNone(headers.get("Mcp-Session-Id"))
        listing = self.rpc("tools/list")[1]["result"]
        self.assertGreater(listing["ttlMs"], 0)
        self.assertEqual(listing["cacheScope"], "public")
        self.assertEqual([tool["name"] for tool in listing["tools"]], TOOL_NAMES)
        for tool in listing["tools"]:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertEqual(tool["outputSchema"]["type"], "object")
            flags = tool["annotations"]
            self.assertIs(flags["readOnlyHint"], tool["name"] == "look_at_the_horse")
            self.assertIs(flags["destructiveHint"], tool["name"] in {"sing_back", "let_her_in"})
            self.assertFalse(flags["openWorldHint"])
        self.assertIn("after", listing["tools"][1]["inputSchema"]["required"])

    def test_previous_revision_and_unknown_initialize_version(self):
        for requested in (LEGACY, "2099-01-01"):
            with self.subTest(requested=requested):
                status, payload, headers = self.initialize(requested)
                self.assertEqual((status, payload["id"]), (200, "hello"))
                self.assertEqual(payload["result"]["protocolVersion"], LEGACY)
                self.assertIsNone(headers.get("Mcp-Session-Id"))
        status, body, _ = self.rpc("notifications/initialized", version=LEGACY, request_id=None)
        self.assertEqual((status, body), (202, b""))
        self.assertEqual(self.rpc("ping", version=LEGACY)[1]["result"], {})
        listing = self.rpc("tools/list", version=LEGACY)[1]["result"]
        self.assertEqual([tool["name"] for tool in listing["tools"]], TOOL_NAMES)
        self.assertIn("ornaments", self.tool("look_at_the_horse", version=LEGACY))

    def test_unsupported_version_and_header_validation(self):
        status, payload, _ = self.rpc("tools/list", version="2099-01-01")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], -32022)
        self.assertEqual(payload["error"]["data"],
                         {"requested": "2099-01-01", "supported": [CURRENT, LEGACY]})
        for overrides in (
            {VERSION_HEADER: LEGACY}, {VERSION_HEADER: None},
            {"Mcp-Method": "server/discover"}, {"Mcp-Method": None},
        ):
            with self.subTest(headers=overrides):
                status, payload, _ = self.rpc("tools/list", headers=overrides)
                self.assertEqual((status, payload["error"]["code"]), (400, -32020))
        status, payload, _ = self.rpc("tools/call", {"name": "look_at_the_horse"},
                                      headers={"Mcp-Name": None})
        self.assertEqual((status, payload["error"]["code"]), (400, -32020))
        self.assertEqual(self.rpc("tools/list", version=None)[0], 400)
        self.assertEqual(self.rpc("tools/list", version=LEGACY,
                                  headers={VERSION_HEADER: "2099-01-01"})[0], 400)
        status, payload, _ = self.rpc("tools/list", {"_meta": {META_VERSION: CURRENT}})
        self.assertEqual((status, payload["error"]["code"]), (400, -32602))

    def test_malformed_json_rpc(self):
        for body, code in (
            (b'{"jsonrpc":', -32700), (b"\xff", -32700), (b"NaN", -32700),
            (b"[]", -32600), (b'[{"jsonrpc":"2.0","id":1,"method":"tools/list"}]', -32600),
            (b'{"jsonrpc":"1.0","method":"tools/list"}', -32600),
            (b'{"jsonrpc":"2.0","id":null,"method":"tools/list"}', -32600),
            (b'{"jsonrpc":"2.0","id":true,"method":"tools/list"}', -32600),
            (b'{"jsonrpc":"2.0","id":1,"result":{}}', -32600),
            (b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":[]}', -32602),
        ):
            with self.subTest(body=body):
                status, payload, _ = self.post(raw=body)
                self.assertEqual((status, payload["error"]["code"]), (400, code))
        status, payload, _ = self.rpc("some/method", request_id=12)
        self.assertEqual((status, payload["id"], payload["error"]["code"]), (404, 12, -32601))

    def test_notifications_acknowledge_without_acting(self):
        visit = self.tool("hear_the_knock")
        args = {"visit_id": visit["visit_id"], "after": visit["after"]}
        status, body, headers = self.rpc("tools/call", {"name": "let_her_in", "arguments": args},
                                         request_id=None)
        self.assertEqual((status, body, headers["Content-Length"]), (202, b"", "0"))
        status, body, _ = self.rpc("notifications/cancelled", {"requestId": 7},
                                    version=LEGACY, request_id=None)
        self.assertEqual((status, body), (202, b""))
        status, body, _ = self.rpc("notifications/example", version=None, request_id=None)
        self.assertEqual((status, body), (202, b""))
        self.assertEqual(self.tool("let_her_in", args)["reason"], "invited")

    def test_unknown_tool_and_bad_arguments(self):
        status, payload, _ = self.rpc("tools/call", {"name": "no_such_tool"})
        self.assertEqual((status, payload["error"]["code"]), (200, -32602))
        status, payload, _ = self.rpc("tools/call", {"name": "sing_back", "arguments": []})
        self.assertEqual((status, payload["error"]["code"]), (200, -32602))
        visit = self.tool("hear_the_knock")
        args = {"visit_id": visit["visit_id"], "line": "Too short"}
        for invalid in ({}, {"after": True}, {"after": "2"}, {"after": 0},
                        {"after": 2, "line": 4}, {"after": 2, "line": "two\nlines"},
                        {"after": 2, "visit_id": "\ud800"}):
            with self.subTest(arguments=invalid):
                error = self.tool("sing_back", {**args, **invalid}, error=True)
                self.assertEqual(error["code"], "invalid_arguments")
                self.assertTrue(error["next_step"])
        self.assertEqual(self.sing(visit, "Too short")["after"], 3)

    def test_accept_methods_and_body_limit(self):
        for accept in (None, "application/json", "text/event-stream",
                       "application/json;q=0, text/event-stream"):
            self.assertEqual(self.rpc("tools/list", headers={"Accept": accept})[0], 406)
        self.assertEqual(self.rpc("tools/list", headers={
            "Accept": "Application/JSON; q=0.5, Text/Event-Stream",
        })[0], 200)
        self.assertEqual(self.rpc("tools/list", headers={"Content-Type": "text/plain"})[0], 415)
        message = b'{"jsonrpc":"2.0","id":4,"method":"ping"}'
        headers = {VERSION_HEADER: LEGACY}
        self.assertEqual(self.post(raw=message.ljust(16384), headers=headers)[0], 200)
        self.assertEqual(self.post(raw=message.ljust(16385), headers=headers)[0], 413)
        for method in ("GET", "HEAD", "DELETE"):
            status, _, reply = self.request(method, "/mcp")
            self.assertEqual((status, reply["Allow"]), (405, "POST"))

    def test_origin_checked_against_local_and_configured_addresses(self):
        port = self.server.server_port
        with patch.dict(os.environ, {"MARI_PUBLIC_ORIGIN": "https://mari.example/"}):
            for origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}",
                           "https://mari.example"):
                self.assertEqual(self.rpc("tools/list", headers={"Origin": origin})[0], 200)
            for origin in ("https://bad.example", "null", "", "https://mari.example/wrong"):
                status, payload, _ = self.rpc("tools/list", headers={
                    "Origin": origin, "Host": "bad.example",
                })
                self.assertEqual(status, 403)
                self.assertNotIn("id", payload)
            self.assertEqual(self.request("GET", "/mcp", headers={
                "Origin": "https://bad.example",
            })[0], 403)

    def test_mcp_accepts_each_configured_public_origin(self):
        with patch.dict(os.environ, {"MARI_PUBLIC_ORIGIN": "https://mari.example/ , https://play.example/"}):
            for origin in ("https://mari.example", "https://play.example"):
                self.assertEqual(self.rpc("tools/list", headers={"Origin": origin})[0], 200)

    def test_llms_txt_and_page_link(self):
        with patch.dict(os.environ, {"MARI_PUBLIC_ORIGIN": ""}):
            status, text, headers = self.request("GET", "/llms.txt", headers={
                "Host": "untrusted.example",
            })
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "text/plain")
        self.assertIn(b"Endpoint: /mcp", text)
        self.assertNotIn(b"untrusted.example", text)
        self.assertIn(b"/api/visits", text)
        self.assertIn(b"hear_the_knock", text)
        with patch.dict(os.environ, {"MARI_PUBLIC_ORIGIN": "https://mari.example/"}):
            text = self.request("GET", "/llms.txt")[1]
            self.assertIn(b"Endpoint: https://mari.example/mcp", text)
        self.assertIn(b'href="/llms.txt">Playing as an AI? Read /llms.txt',
                      self.request("GET", "/")[1])


if __name__ == "__main__":
    unittest.main()
