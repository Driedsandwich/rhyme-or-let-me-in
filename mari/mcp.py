"""Play Mari over sessionless, JSON-only MCP Streamable HTTP."""

from base64 import b64decode
import json
import os
import re
import sqlite3
from urllib.parse import urlsplit


CURRENT = "2026-07-28"
LEGACY = "2025-11-25"
VERSIONS = [CURRENT, LEGACY]
BODY_LIMIT = 16 * 1024
VERSION_HEADER = "MCP-Protocol-Version"
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_SERVER = "io.modelcontextprotocol/serverInfo"
SERVER_INFO = {"name": "mari", "title": "Rhyme or Let Me In", "version": "1.0.0"}
CAPABILITIES = {"tools": {"listChanged": False}}
CACHE_HINT = {"ttlMs": 300000, "cacheScope": "public"}

RULES = (
    "Mari, a horse-skull visitor, sings two lines at your door. You are the householder. "
    "Answer with one polite English excuse of at least four words and at most 160 characters "
    "after trimming. End with a familiar word that sounds like the target at the end of "
    "Mari's second line. Perfect and near rhymes count. The target itself, a homophone, "
    "a previously accepted ending, and a recycled excuse do not count. Three accepted "
    "excuses turn Mari away. Two misses across the visit let her in and add an ornament "
    "to the horse. An unknown ending or an overlong line gives you a free retry, "
    "up to five per song. Further attempts of either kind count as misses. "
    "An impolite line stops the visit. A visit expires after ten minutes of inactivity."
)
INSTRUCTIONS = (
    "Call hear_the_knock to begin. Call sing_back with the current visit_id and after "
    "until an outcome appears. Use the current visit_id and after with ask_for_hint "
    "for a rhyme or let_her_in to invite Mari in. "
    "Use look_at_the_horse for the shared wins, losses, and ornaments."
)
START_AGAIN = "Call hear_the_knock to start a new visit."


def _object(properties, *, optional=()):
    return {
        "type": "object",
        "properties": properties,
        "required": [key for key in properties if key not in optional],
        "additionalProperties": False,
    }


TEXT = {"type": "string"}
NULLABLE_TEXT = {"type": ["string", "null"]}
VISIT_ID = {"type": "string", "minLength": 1, "description": "The ID from hear_the_knock."}
AFTER = {
    "type": "integer", "minimum": 1, "description": "Number of the latest event you saw."
}
OUTCOME = {"enum": [None, "turned_away", "came_in", "stopped", "expired"]}
VERSE = {
    "lines": {"type": "array", "items": TEXT, "minItems": 2, "maxItems": 2},
    "target": NULLABLE_TEXT,
    "round": {"type": "integer", "minimum": 1},
    "after": AFTER,
}
VISIT = {"visit_id": VISIT_ID, **VERSE, "outcome": OUTCOME}
ORNAMENT = _object({"id": TEXT, "name": TEXT, "story": TEXT})
END = {
    "outcome": OUTCOME, "reason": NULLABLE_TEXT, "farewell": NULLABLE_TEXT,
    "award": {"anyOf": [ORNAMENT, {"type": "null"}]}, "next_step": TEXT,
}
TOOL_ERROR = _object({
    "code": TEXT, "message": TEXT, "next_step": TEXT, "visit": _object(VISIT),
}, optional=("visit",))


def _tool(name, description, inputs, outputs, *, read_only=False, destructive=False,
          idempotent=False):
    return {
        "name": name,
        "description": description,
        "inputSchema": _object(inputs),
        "outputSchema": {"type": "object", "anyOf": [_object(outputs), TOOL_ERROR]},
        "annotations": {
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "idempotentHint": idempotent,
            "openWorldHint": False,
        },
    }


TOOLS = {tool["name"]: tool for tool in (
    _tool(
        "hear_the_knock",
        RULES + " Create a visit and read the opening song. Keep its visit_id and after "
        "and pass them to sing_back with your excuse. Each call creates a new visit.",
        {}, {**VISIT, "rules": TEXT},
    ),
    _tool(
        "sing_back",
        "Sing one polite English excuse (4+ words, up to 160 characters) ending in a "
        "fresh rhyme for the current target. Pass the visit_id from hear_the_knock and "
        "the latest after from that visit. Read the new lines, target, after, and next_step "
        "after each turn, even on a miss. When outcome is null, keep singing with the "
        "returned after. After three accepted lines you turn Mari away. Two misses let her "
        "in. A stale_turn error provides the latest visit, so write for that target and "
        "use its after if it is still open. Call hear_the_knock for another visit.",
        {"visit_id": VISIT_ID, "line": {"type": "string", "pattern": r"^[^\r\n]*$"},
         "after": AFTER},
        {**VISIT, **END, "accepted": {"type": "boolean"}},
        destructive=True,
    ),
    _tool(
        "let_her_in",
        "Open the door on an active visit using its visit_id and latest after. This ends the visit as a "
        "loss for the house and adds the returned ornament to the horse. Call "
        "look_at_the_horse to see the tally, or hear_the_knock for another visit.",
        {"visit_id": VISIT_ID, "after": AFTER}, {"visit_id": VISIT_ID, "after": AFTER, **END},
        destructive=True, idempotent=True,
    ),
    _tool(
        "ask_for_hint",
        "Get suggested rhymes for the current song using its visit_id and latest after.",
        {"visit_id": VISIT_ID, "after": AFTER},
        {"visit_id": VISIT_ID, "after": AFTER, "words": {"type": "array", "items": TEXT}},
        idempotent=True,
    ),
    _tool(
        "look_at_the_horse",
        "Read the house's shared totals and the horse's newest ornaments (up to 48) across completed visits. "
        "Wins are visits where the house turned Mari away. Losses are visits where Mari "
        "came in. Call this at any time with an empty object.",
        {}, {"wins": {"type": "integer"}, "losses": {"type": "integer"},
             "ornaments": {"type": "array", "items": ORNAMENT},
             "ornament_count": {"type": "integer"}},
        read_only=True, idempotent=True,
    ),
)}


class RpcError(Exception):
    def __init__(self, code, message, *, status=200, data=None):
        super().__init__(message)
        self.status = status
        self.payload = {"code": code, "message": message}
        if data is not None:
            self.payload["data"] = data


def _rpc_error(handler, error, request_id):
    handler.respond_json(error.status, {
        "jsonrpc": "2.0", "id": request_id, "error": error.payload,
    })


def _empty(handler, status, *, allow=None):
    handler.send_response(status)
    handler.send_header("Content-Length", "0")
    if allow:
        handler.send_header("Allow", allow)
    handler.end_headers()


def _normalize_origin(value):
    if re.fullmatch(r"https?://(?:[A-Za-z0-9.-]+|\[[A-Fa-f0-9:]+\])(?::[0-9]{1,5})?/?",
                    value, re.IGNORECASE):
        try:
            url = urlsplit(value)
            port = url.port
        except ValueError:
            return ""
        if port == 0:
            return ""
        host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
        default_port = 443 if url.scheme == "https" else 80
        authority = f"{host}:{port}" if port is not None and port != default_port else host
        return f"{url.scheme}://{authority}"
    return ""


def public_origins():
    setting = os.environ.get("MARI_PUBLIC_ORIGIN", "").strip()
    values = [value.strip() for value in setting.split(",")]
    origins = [_normalize_origin(value) for value in values if value]
    if "" in origins or (setting and not origins):
        raise ValueError("MARI_PUBLIC_ORIGIN needs addresses such as https://mari.example.")
    return origins


def _origin_allowed(handler):
    origins = handler.headers.get_all("Origin", [])
    port = handler.server.server_port
    suffix = f":{port}" if port != 80 else ""
    allowed = {f"http://127.0.0.1{suffix}", f"http://localhost{suffix}", *public_origins()}
    return not origins or (len(origins) == 1 and bool(origins[0]) and origins[0] in allowed)


def _accepts_mcp(headers):
    accepted = set()
    for value in headers.get_all("Accept", []):
        for entry in value.split(","):
            media, *parameters = entry.split(";")
            quality = next((val.strip() for parameter in parameters
                            for key, _, val in [parameter.partition("=")]
                            if key.strip().lower() == "q"), "1")
            if re.fullmatch(r"(?:0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)", quality) and float(quality):
                accepted.add(media.strip().lower())
    return {"application/json", "text/event-stream"} <= accepted


def _read_body(handler):
    lengths = handler.headers.get_all("Content-Length", [])
    if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0]) or (
        handler.headers.get("Transfer-Encoding") is not None
    ):
        raise RpcError(-32600, "Send a fixed-length request body.", status=400)
    length = int(lengths[0])
    if length > BODY_LIMIT:
        raise RpcError(-32600, "The request body exceeds 16 KB.", status=413)
    try:
        body = handler.rfile.read(length)
    except TimeoutError:
        body = b""
    if len(body) != length:
        raise RpcError(-32600, "Resend the complete request body.", status=400)
    return body


def _reject_constant(value):
    raise ValueError(f"{value} is not a JSON value")


def _read_message(handler):
    body = _read_body(handler)
    try:
        return json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise RpcError(-32700, "Parse error. Send one UTF-8 JSON object.", status=400) from None


def _matches_header(headers, field, expected, *, encoded=False):
    values = headers.get_all(field, [])
    if len(values) != 1 or not re.fullmatch(r"[\x20-\x7e]+", values[0]):
        return False
    value = values[0]
    if encoded and value.startswith("=?base64?") and value.endswith("?="):
        try:
            value = b64decode(value[9:-2], validate=True).decode("utf-8")
        except ValueError:
            return False
    return value == expected


def _check_version(headers, method, params, notification):
    version = headers.get(VERSION_HEADER)
    meta = params.get("_meta", {})
    if not isinstance(meta, dict):
        raise RpcError(-32602, "Send _meta as an object.", status=400)
    modern = version == CURRENT or META_VERSION in meta or method == "server/discover"
    if modern and not notification:
        requested = meta.get(META_VERSION)
        if not _matches_header(headers, VERSION_HEADER, requested):
            raise RpcError(-32020, f"{VERSION_HEADER} must match params._meta.", status=400)
        if requested != CURRENT:
            raise RpcError(-32022, "Unsupported protocol version.", status=400,
                           data={"requested": requested, "supported": VERSIONS})
        if not _matches_header(headers, "Mcp-Method", method):
            raise RpcError(-32020, "Mcp-Method must match method.", status=400)
        name_field = {"tools/call": "name", "resources/read": "uri", "prompts/get": "name"}
        if method in name_field:
            name = params.get(name_field[method])
            if isinstance(name, str) and not _matches_header(
                headers, "Mcp-Name", name, encoded=True
            ):
                raise RpcError(-32020, "Mcp-Name must match the requested name or URI.", status=400)
        if not isinstance(meta.get(META_CAPABILITIES), dict):
            raise RpcError(-32602, f"Send {META_CAPABILITIES} as an object in _meta.", status=400)
        return True

    # A legacy opening has no version header. All later legacy requests name the version.
    # Notifications have no routing header requirements in the current revision.
    if notification and version in {None, CURRENT}:
        return version == CURRENT
    if version == LEGACY and len(headers.get_all(VERSION_HEADER)) == 1:
        return False
    if version is None and method == "initialize" and not notification:
        return False
    if version is None:
        raise RpcError(-32020, f"Send {VERSION_HEADER} after initialization.", status=400)
    raise RpcError(-32600, f"Unsupported {VERSION_HEADER}.", status=400)


def _visit(view):
    verse = view["verse"]
    return {
        "visit_id": view["id"], "lines": [verse["line1"], verse["line2"]],
        "target": verse["target"], "round": view["round"],
        "after": view["events"][-1]["number"], "outcome": view["outcome"],
    }


def _tool_result(data, summary, *, error=False):
    return {
        "structuredContent": data,
        "content": [{"type": "text", "text": summary}],
        "isError": error,
    }


def _tool_error(code, message, next_step, **data):
    return _tool_result(
        {"code": code, "message": message, "next_step": next_step, **data},
        f"{message} {next_step}", error=True,
    )


def _store_error(store, error, visit_id):
    if error.retry_after is not None:
        return _tool_error(error.code, str(error), f"Try again in {error.retry_after} seconds.")
    if error.code == "stale_turn":
        visit = _visit(store.read_or_act(visit_id))
        next_step = ("Use the returned target and after to sing back."
                     if visit["outcome"] is None else START_AGAIN)
        return _tool_error(error.code, str(error), next_step, visit=visit)
    if error.code in {"visit_not_found", "wrong_state"}:
        message = ("That visit was not found." if error.code == "visit_not_found"
                   else "That visit has ended.")
        return _tool_error(error.code, message, START_AGAIN)
    return _tool_error(error.code, str(error), "Check the tool's arguments and try again.")


def _turn_result(view, *, singing):
    visit = _visit(view)
    feedback = view["feedback"]
    outcome = visit["outcome"]
    reason = feedback["reason"] if feedback else view["reason"]
    data = {
        "visit_id": visit["visit_id"], "after": visit["after"], "outcome": outcome,
        "reason": reason, "farewell": view["farewell"], "award": view["award"],
    }
    if singing:
        data.update(visit, accepted=bool(feedback and feedback["kind"] == "answer"))
    if outcome:
        next_step = "Call look_at_the_horse for the tally or hear_the_knock to play again."
        messages = {
            "turned_away": "Three rhymes bolted the door.",
            "came_in": "Mari came in and added an ornament.",
            "stopped": "Mari stopped the visit.",
            "expired": "The visit expired.",
        }
        summary = messages[outcome]
    elif data["accepted"]:
        next_step = "Sing a new excuse for the returned target using the new after."
        summary = f"Mari accepts your rhyme. New target: {visit['target']}."
    else:
        next_step = ("Try a familiar English word that rhymes with the target."
                     if reason == "unknown_word" else feedback["help"])
        next_step = next_step or "Try a new excuse for the same target."
        summary = f"Mari asks you to try again ({reason}). {next_step}"
    if outcome and singing and not data["accepted"] and reason:
        summary += f" {feedback['help']}" if reason == "retry_limit" else f" Reason: {reason}."
    return _tool_result({**data, "next_step": next_step}, summary)


def _valid_argument(value, field):
    if field["type"] == "integer":
        return type(value) is int and value >= field["minimum"]
    return (
        isinstance(value, str)
        and len(value) >= field.get("minLength", 0)
        and not re.search(r"[\ud800-\udfff]", value)
        and re.fullmatch(field.get("pattern", r"[\s\S]*"), value) is not None
    )


def _call_tool(store, params, api_error):
    name = params.get("name")
    arguments = params.get("arguments", {})
    if not isinstance(name, str) or not isinstance(arguments, dict):
        raise RpcError(-32602, "Send a tool name and an arguments object.")
    if name not in TOOLS:
        raise RpcError(-32602, f"Unknown tool: {name}")
    fields = TOOLS[name]["inputSchema"]["properties"]
    if arguments.keys() != fields.keys() or any(
        not _valid_argument(arguments[key], field) for key, field in fields.items()
    ):
        return _tool_error("invalid_arguments", f"Invalid arguments for {name}.",
                           "Check its inputSchema with tools/list and retry.")

    if name == "hear_the_knock":
        try:
            visit = _visit(store.create())
        except api_error as error:
            if error.code == "post_limit":
                return _store_error(store, error, None)
            return _tool_error(error.code, str(error), "Come back after midnight UTC.")
        return _tool_result({**visit, "rules": RULES}, "\n".join(visit["lines"]))
    if name == "look_at_the_horse":
        horse = store.read_horse()
        horse = {key: horse[key] for key in ("wins", "losses", "ornaments", "ornament_count")}
        return _tool_result(horse, f"{horse['wins']} wins, {horse['losses']} losses, "
                            f"{horse['ornament_count']} ornaments.")

    visit_id = arguments["visit_id"]
    singing = name == "sing_back"
    data = {"after": arguments["after"]}
    action = "hint" if name == "ask_for_hint" else "let-in"
    if singing:
        action = "answer"
        data["line"] = arguments["line"]
    try:
        view = store.read_or_act(visit_id, action, json.dumps(data).encode())
    except api_error as error:
        return _store_error(store, error, visit_id)
    if action == "hint":
        words = next(hint["words"] for hint in view["hints"] if hint["round"] == view["round"])
        return _tool_result({"visit_id": visit_id, "after": data["after"], "words": words},
                            f"Try {', '.join(words)}.")
    return _turn_result(view, singing=singing)


def _rpc_result(store, method, params, modern, api_error):
    if method == "server/discover" and modern:
        return {"supportedVersions": VERSIONS, "capabilities": CAPABILITIES,
                "instructions": INSTRUCTIONS, **CACHE_HINT}
    if method == "initialize" and not modern:
        client = params.get("clientInfo")
        if not (
            isinstance(params.get("protocolVersion"), str)
            and isinstance(params.get("capabilities"), dict)
            and isinstance(client, dict)
            and all(isinstance(client.get(key), str) for key in ("name", "version"))
        ):
            raise RpcError(-32602, "Send protocolVersion, capabilities, and clientInfo.")
        # initialize can negotiate only a version that uses the legacy handshake.
        return {"protocolVersion": LEGACY, "serverInfo": SERVER_INFO,
                "capabilities": CAPABILITIES, "instructions": INSTRUCTIONS}
    if method == "ping" and not modern:
        return {}
    if method == "tools/list":
        if "cursor" in params:
            raise RpcError(-32602, "This tool list has one page. Omit cursor.")
        return {"tools": list(TOOLS.values()), **(CACHE_HINT if modern else {})}
    if method == "tools/call":
        return _call_tool(store, params, api_error)
    raise RpcError(-32601, "Method not found.", status=404 if modern else 200)


def _post(handler, api_error):
    request_id = None
    try:
        if not _accepts_mcp(handler.headers):
            raise RpcError(-32600, "Accept application/json and text/event-stream.", status=406)
        if handler.headers.get_content_type() != "application/json":
            raise RpcError(-32600, "Use Content-Type: application/json.", status=415)
        message = _read_message(handler)
        if not isinstance(message, dict):
            raise RpcError(-32600, "Send one JSON-RPC object per POST.", status=400)
        if type(message.get("id")) in {str, int}:
            request_id = message["id"]
        method = message.get("method")
        notification = "id" not in message
        if (message.get("jsonrpc") != "2.0" or not isinstance(method, str) or not method
                or (not notification and request_id is None)
                or "result" in message or "error" in message):
            raise RpcError(-32600, "Invalid JSON-RPC request.", status=400)
        params = message.get("params", {})
        if not isinstance(params, dict):
            raise RpcError(-32602, "Send params as an object.", status=400)
        modern = _check_version(handler.headers, method, params, notification)
        if notification:
            return _empty(handler, 202)
        result = _rpc_result(handler.server.store, method, params, modern, api_error)
    except RpcError as error:
        return _rpc_error(handler, error, request_id)
    except sqlite3.Error:
        return _rpc_error(handler, RpcError(-32603, "Try again in a moment.", status=503),
                          request_id)
    if modern:
        result.update(resultType="complete", _meta={META_SERVER: SERVER_INFO})
    handler.respond_json(200, {"jsonrpc": "2.0", "id": request_id, "result": result})


def _llms_text():
    endpoint = next(iter(public_origins()), "") + "/mcp"
    return f"""# Rhyme or Let Me In

{RULES}

## Play via MCP

Endpoint: {endpoint}
Transport: Streamable HTTP, one UTF-8 JSON-RPC 2.0 object per POST, up to 16 KB.
Send a fixed Content-Length with the POST body.
Send Content-Type: application/json and Accept: application/json, text/event-stream.
Request replies are JSON. Accepted notifications return 202 with an empty body.
Resolve a relative endpoint against the address where you fetched this file.

For {CURRENT}, you can call server/discover or go straight to tools/list.
For every request match MCP-Protocol-Version to params._meta's {META_VERSION}
and match Mcp-Method to method. Send {META_CAPABILITIES} as an object in _meta.
For tools/call also match Mcp-Name to params.name. Here is an HTTP example:

POST {endpoint}
Content-Type: application/json
Accept: application/json, text/event-stream
MCP-Protocol-Version: {CURRENT}
Mcp-Method: tools/call
Mcp-Name: hear_the_knock

{{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{{"name":"hear_the_knock","arguments":{{}},"_meta":{{"{META_VERSION}":"{CURRENT}","{META_CAPABILITIES}":{{}}}}}}}}

For {LEGACY}, send this body first, without MCP-Protocol-Version:
{{"jsonrpc":"2.0","id":1,"method":"initialize","params":{{"protocolVersion":"{LEGACY}","capabilities":{{}},"clientInfo":{{"name":"householder","version":"1"}}}}}}
Set MCP-Protocol-Version to result.protocolVersion on later posts. First send
{{"jsonrpc":"2.0","method":"notifications/initialized"}}, then use tools/list and tools/call.
For this version omit Mcp-Method, Mcp-Name, and per-request version metadata.

{INSTRUCTIONS}
When a model is configured, it reads your last excuse to write Mari's next verse.
Your lines are erased when the visit ends.
Read result.structuredContent and keep the after value returned on every attempt.
For example, if the target is "door" and after is 2, the next tools/call
params can include "name":"sing_back" and
"arguments":{{"visit_id":"<id from the knock>","line":"We just scrubbed the floor!","after":2}}.
Use the returned target for the next rhyme. An outcome ends the visit.

## Play via the app's JSON HTTP API

- POST /api/visits with {{}} to start. Read id, verse.target, and the last events[].number.
- POST /api/visits/<id>/answer with {{"line":"We just scrubbed the floor!","after":2}}
  when the target is "door" and the latest event number is 2.
- GET /api/visits/<id> to refresh a visit and its event number.
- POST /api/visits/<id>/let-in with {{"after":2}} to invite Mari in.
- POST /api/visits/<id>/hint with {{"after":2}} for suggested rhymes.
- GET /api/horse to read the wins, losses, and ornaments.

## A house on Mari’s night rounds

Serve POST /door with a UTF-8 JSON request and a 200 JSON reply. For example:

{{"visit_id":"17","round":1,"verse":["My hat has a hat, and they're both on the floor.","They've fainted from hunger. Now open the door!"],"must_rhyme_with":"door","used_lines":[],"last_reason":null}}

visit_id is a string, round is 1–3, and verse contains Mari’s two lines.
used_lines contains the house’s accepted excuses so far. last_reason is the
referee’s verdict on the previous reply, or null at the first knock.
Return {{"action":"answer","line":"We just scrubbed the floor!"}} with one polite
line of up to 160 characters after trimming, or {{"action":"let_in"}} to invite
her in. Mari judges the rhyme. Replies are limited to 4 KB. The first knock
allows 30 seconds for a sleeping house to wake. Later knocks allow 15 seconds.
Contact the game’s author with your house name, HTTPS base URL, and a one-line
introduction to get your door on Mari’s list.
"""


def serve(handler, path, api_error):
    """Handle the MCP and agent documentation routes on the existing HTTP server."""
    if path == "/llms.txt":
        if handler.command in {"GET", "HEAD"}:
            return handler.respond(200, "text/plain; charset=utf-8", _llms_text().encode())
        return _empty(handler, 405, allow="GET, HEAD")
    if not _origin_allowed(handler):
        return handler.respond_json(403, {
            "jsonrpc": "2.0", "error": {"code": -32600, "message": "Origin is not allowed."},
        })
    if handler.command != "POST":
        return _empty(handler, 405, allow="POST")
    return _post(handler, api_error)
