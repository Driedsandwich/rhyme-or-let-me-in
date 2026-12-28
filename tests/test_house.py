"""Exercise Mari's night rounds with real loopback HTTP and SQLite."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread
import time
import unittest
from unittest.mock import patch

from house import HouseAgent, HouseHandler, HouseServer
from mari import door, match, rhyme
from play import HOUSE_VISITS, PlayServer, ROOT


class HouseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lexicon = rhyme.load(ROOT / "data" / "cmudict.dict")
        cls.hints = json.loads((ROOT / "data" / "bank.json").read_text())["hints"]

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch("play.rhyme.load", return_value=self.lexicon))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.database = directory / "visits.sqlite3"
        self.roster = directory / "houses.json"
        self.house_db = directory / "house.sqlite3"
        self.first = self.serve(HouseServer(0, "The Kettle", self.house_db))
        self.second = self.serve(HouseServer(0, "The Committee", self.house_db))
        self.entries = [
            {"id": key, "name": server.agent.name, "base_url": f"http://127.0.0.1:{server.server_port}",
             "intro": intro}
            for key, server, intro in (
                ("kettle", self.first, "There’s tea on the hob."),
                ("committee", self.second, "The latch has its own committee."),
            )
        ]
        self.roster.write_text(json.dumps(self.entries))

    def serve(self, server):
        self.enterContext(server)
        self.enterContext(patch.object(server, "public", True, create=True))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        return server

    def start_game(self):
        self.game = self.serve(PlayServer(0, self.database, roster_path=self.roster))

    @staticmethod
    def request(port, method, path, data=None):
        body = None if data is None else json.dumps(data)
        headers = {"Content-Type": "application/json"} if body else {}
        with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            payload = response.read()
            if response.headers.get_content_type() == "application/json":
                payload = json.loads(payload)
            return response.status, response.headers, payload

    def api(self, method="GET", path=HOUSE_VISITS, data=None):
        return self.request(self.game.server_port, method, path, data)

    def send_mari(self, house="kettle"):
        status, _, accepted = self.api("POST", data={"house": house})
        self.assertEqual(status, 202, accepted)
        self.assertIsInstance(accepted["id"], int)
        return accepted["id"]

    def detail(self, visit_id):
        status, _, visit = self.api(path=f"{HOUSE_VISITS}/{visit_id}")
        self.assertEqual(status, 200, visit)
        return visit

    def finished(self, visit_id, timeout=4):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            visit = self.detail(visit_id)
            if visit["outcome"] is not None:
                return visit
            time.sleep(.015)
        self.fail(f"Visit {visit_id} did not finish")

    def rhyme_answer(self, turn):
        ending = self.hints[turn["must_rhyme_with"]][0]
        setups = ("Please mind the patchwork marked", "My lantern has a label saying",
                  "There’s a robin guarding a basket of")
        return {"action": "answer", "line": f"{setups[turn['round'] - 1]} {ending}."}

    def fake_reply(self, send):
        def do_post(handler):
            body = json.loads(handler.read_body())
            send(handler, body)
        self.enterContext(patch.object(HouseHandler, "do_POST", do_post))

    def launch(self, arguments):
        process = subprocess.Popen([sys.executable, "-u", *arguments], cwd=ROOT,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(process.stdout.close)

        def stop():
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)

        self.addCleanup(stop)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(6), "server did not start")
            line = process.stdout.readline().decode().strip()
        self.assertIn("http://127.0.0.1:", line)
        return process, int(line.rsplit(":", 1)[-1])

    def test_two_house_processes_serve_their_own_names_and_written_excuses(self):
        processes = [self.launch(["house.py", "--name", name, "--port", "0",
                                   "--db", str(self.house_db)])[1]
                     for name in ("The Kettle <&>", "The Committee")]
        replies = []
        for port, name in zip(processes, (b"The Kettle &lt;&amp;&gt;", b"The Committee")):
            self.assertEqual(self.request(port, "GET", "/healthz")[2], {"ok": True})
            status, _, page = self.request(port, "GET", "/")
            self.assertEqual(status, 200)
            self.assertIn(name, page)
            self.assertIn(b"This house is on the list.", page)
            actions = set()
            good_lines = set()
            for index in range(30):
                turn = {"visit_id": str(index), "round": 1, "verse": ["Mind the floor", "Open the door"],
                        "must_rhyme_with": "door", "used_lines": [], "last_reason": None}
                status, _, reply = self.request(port, "POST", "/door", turn)
                self.assertEqual(status, 200)
                actions.add(reply["action"])
                if reply["action"] == "answer":
                    ending = rhyme.last_word(reply["line"])
                    if ending != "door":
                        self.assertIn(ending, self.hints["door"])
                        good_lines.add(reply["line"])
                    else:
                        actions.add("miss")
            self.assertEqual(actions, {"answer", "let_in", "miss"})
            replies.append(good_lines)
        self.assertTrue(replies[0] and replies[1] and replies[0].isdisjoint(replies[1]))
        self.assertEqual(self.request(processes[0], "POST", "/door", {"round": True})[0], 400)

    def test_gateway_writes_house_reply_and_bad_gateway_falls_back(self):
        calls = []
        messages = ['{"action":"answer","line":"We lock up every night."}', 'broken', 'broken']

        class Gateway(BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                content = messages.pop(0)
                data = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        gateway = self.serve(ThreadingHTTPServer(("127.0.0.1", 0), Gateway))
        with patch.dict(os.environ, {"MARI_GATEWAY": "http://sprite.internal/v1/gateway/test",
                                     "MARI_MODEL": "local-model", "MARI_REASONING": "none"}):
            self.first.agent = HouseAgent("The Kettle", self.house_db)
        self.enterContext(patch("mari.brain.HTTPConnection", side_effect=lambda host, timeout:
                                HTTPConnection("127.0.0.1", gateway.server_port, timeout=timeout)))
        turn = {"visit_id": "1", "round": 1, "verse": ["Mind the floor", "Open the door"],
                "must_rhyme_with": "door", "used_lines": [], "last_reason": None}
        expected = HouseAgent("The Kettle", self.house_db).reply(turn)
        self.assertEqual(self.request(self.first.server_port, "POST", "/door", turn)[2],
                         {"action": "answer", "line": "We lock up every night."})
        self.assertEqual(self.request(self.first.server_port, "POST", "/door", turn)[2], expected)
        self.assertEqual([path for path, _ in calls], ["/v1/gateway/test/chat/completions"] * 3)
        first_call = calls[0][1]
        self.assertEqual(first_call["model"], "local-model")
        self.assertEqual(first_call["reasoning_effort"], "none")
        self.assertEqual(json.loads(first_call["messages"][1]["content"]), {"house_name": "The Kettle", **turn})

    def test_house_stops_calling_the_model_after_its_daily_share(self):
        with patch.dict(os.environ, {"MARI_GATEWAY": "http://sprite.internal/v1/gateway/test",
                                     "MARI_MODEL": "local-model", "MARI_DAILY_CALLS": "2"}):
            agent = HouseAgent("The Kettle", self.house_db)
            reopened = HouseAgent("The Kettle", self.house_db)
        turn = {"visit_id": "1", "round": 1, "verse": ["Mind the floor", "Open the door"],
                "must_rhyme_with": "door", "used_lines": [], "last_reason": None}
        with patch("mari.brain.ChatRequest.complete", return_value="broken") as complete:
            written = agent.reply(turn)
            self.assertEqual(reopened.reply(turn), written)
            self.assertEqual(agent.reply(turn), written)
        self.assertEqual(complete.call_count, 2)

    def test_house_caps_posts_across_callers(self):
        self.first.post_limit = 1
        turn = {"visit_id": "1", "round": 1, "verse": ["Mind the floor", "Open the door"],
                "must_rhyme_with": "door", "used_lines": [], "last_reason": None}
        self.assertEqual(self.request(self.first.server_port, "POST", "/door", {})[0], 400)
        self.assertEqual(self.request(self.first.server_port, "POST", "/door", turn)[0], 200)
        status, headers, _ = self.request(self.first.server_port, "POST", "/door", turn)
        self.assertEqual(status, 429)
        self.assertGreater(int(headers["Retry-After"]), 0)

    def test_mari_writes_her_own_night_verses_when_a_model_answers(self):
        self.fake_reply(lambda handler, turn: handler.respond_json(200, self.rhyme_answer(turn)))
        self.start_game()
        store = self.game.store
        written = []

        def write_verse(target, round_number, excuse, ornaments, previous, lexicon, reserve):
            with store.write():  # The database must be free while the model thinks.
                written.append(excuse)
            return match.Verse(f"My tinsel tells me of a {self.hints[target][1]}",
                               f"I heard your tale beside the {target}", "model")

        with patch.object(store.brain, "path", "/fake"), patch.object(store.brain, "write_verse", write_verse):
            visit = self.finished(self.send_mari())
        self.assertEqual(visit["outcome"], "turned_away")
        self.assertEqual(len(written), 2)
        self.assertEqual(sum("My tinsel tells me" in (event["text"] or "") for event in visit["events"]), 2)
        self.assertEqual(store.read_horse()["brain"]["lines_written"], 2)

    def test_three_rhymes_win_at_one_house_and_the_other_invites_mari_in(self):
        received = []

        def answer(turn):
            received.append(turn)
            return self.rhyme_answer(turn)

        self.first.agent.reply = answer
        self.second.agent.reply = lambda turn: {"action": "let_in"}
        self.start_game()
        won = self.finished(self.send_mari())
        self.assertEqual(won["outcome"], "turned_away")
        self.assertIsNone(won["award"])
        self.assertEqual([turn["round"] for turn in received], [1, 2, 3])
        self.assertEqual([turn["last_reason"] for turn in received], [None, "perfect", "perfect"])
        answers = [event["text"] for event in won["events"] if event["kind"] == "answer"]
        self.assertEqual(len(answers), 3)
        self.assertEqual(received[-1]["used_lines"], answers[:2])
        self.assertEqual(received[-1]["visit_id"], str(won["id"]))
        self.assertEqual([e["number"] for e in won["events"]], list(range(1, 9)))
        invited = self.finished(self.send_mari("committee"))
        self.assertEqual((invited["outcome"], invited["reason"]), ("came_in", "invited"))
        self.assertEqual(invited["events"][-1]["text"], invited["award"]["id"])
        self.assertEqual(self.detail(won["id"]), won)
        horse = self.api(path="/api/horse")[2]
        self.assertEqual(horse["ornaments"], [invited["award"]])
        self.assertEqual((horse["wins"], horse["losses"]), (0, 0))
        roster = self.api()[2]
        self.assertEqual([entry["id"] for entry in roster["houses"]], ["kettle", "committee"])
        self.assertNotIn("base_url", roster["houses"][0])
        self.assertEqual([item["id"] for item in roster["visits"]], [invited["id"], won["id"]])

    def test_two_misses_are_judged_by_mari_and_html_like_excuse_is_kept_as_text(self):
        line = '<img src=x onerror=alert(1)> The latch has lost its door.'
        received = []
        self.first.agent.reply = lambda turn: received.append(turn) or {"action": "answer", "line": line}
        self.start_game()
        visit = self.finished(self.send_mari())
        self.assertEqual((visit["outcome"], visit["reason"]), ("came_in", "out_of_excuses"))
        stumbles = [event for event in visit["events"] if event["kind"] == "stumble"]
        self.assertEqual([(e["reason"], e["text"]) for e in stumbles], [("same_word", line)] * 2)
        self.assertEqual(received[-1]["last_reason"], "same_word")

    def test_long_reply_gets_free_retry_and_blocked_line_is_never_saved(self):
        long_line = "The cook went to the " + "flour " * 30 + "store."
        blocked = "The fucking cook swept the floor."
        answers = iter([long_line, blocked])
        seen = []
        self.first.agent.reply = lambda turn: seen.append(turn) or {"action": "answer", "line": next(answers)}
        self.start_game()
        visit = self.finished(self.send_mari())
        self.assertEqual((visit["outcome"], visit["reason"], visit["award"]), ("stopped", "not_polite", None))
        self.assertEqual(seen[-1]["last_reason"], "too_long")
        event = visit["events"][-2]
        self.assertEqual((event["kind"], event["text"], event["reason"]), ("stumble", None, "too_long"))
        self.assertNotIn(blocked, json.dumps(visit))
        self.assertNotIn(blocked.encode(), self.database.read_bytes())

    def test_timeout_on_first_knock_leaves_no_ornament(self):
        self.assertEqual(door.FIRST_KNOCK_TIMEOUT, 30)
        arrived = Event()
        release = Event()
        self.addCleanup(release.set)

        def wait(turn):
            arrived.set()
            release.wait(3)
            return {"action": "let_in"}

        self.first.agent.reply = wait
        self.start_game()
        with patch.object(door, "FIRST_KNOCK_TIMEOUT", .25):
            visit_id = self.send_mari()
            self.assertTrue(arrived.wait(2))
            self.assertIsNone(self.detail(visit_id)["outcome"])
            visit = self.finished(visit_id)
        self.assertEqual((visit["outcome"], visit["award"]), ("no_answer", None))

    def test_house_that_keeps_needing_free_retries_cannot_hold_the_slot_forever(self):
        line = "Our cake fell on a blorptastic."
        self.first.agent.reply = lambda turn: {"action": "answer", "line": line}
        self.second.agent.reply = lambda turn: {"action": "let_in"}
        self.start_game()
        with patch("play.HOUSE_VISIT_TIMEOUT", .4):
            visit = self.finished(self.send_mari())
        self.assertEqual((visit["outcome"], visit["award"]), ("no_answer", None))
        retry = visit["events"][-2]
        self.assertEqual((retry["kind"], retry["reason"], retry["text"]), ("stumble", "unknown_word", line))
        self.assertEqual(self.finished(self.send_mari("committee"))["outcome"], "came_in")

    def test_later_deadline_includes_slow_reply_body(self):
        self.assertEqual(door.LATER_KNOCK_TIMEOUT, 15)
        began_body = Event()

        def drip(handler, turn):
            if turn["round"] == 1:
                return handler.respond_json(200, self.rhyme_answer(turn))
            data = b'{"action": "let_in"}'
            handler.send_response(200)
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            try:
                for char in data:
                    handler.wfile.write(bytes([char]))
                    began_body.set()
                    time.sleep(.07)
            except OSError:
                pass

        self.fake_reply(drip)
        self.start_game()
        with patch.object(door, "LATER_KNOCK_TIMEOUT", .30):
            visit_id = self.send_mari()
            self.assertTrue(began_body.wait(2))
            visit = self.finished(visit_id, timeout=.8)
        self.assertEqual((visit["outcome"], visit["award"]), ("no_answer", None))
        self.assertIn("answer", [event["kind"] for event in visit["events"]])

    def test_bad_status_and_broken_replies_end_without_an_award(self):
        cases = [
            (503, b'{"action":"let_in"}'),
            (200, b"not json"),
            (200, b'{"action":"answer","line":7}'),
            (200, b'{"action":"won"}'),
            (200, b'{"action":"answer","line":"Hello\\nagain."}'),
            (200, b'{"action":"answer","line":"\\ud800"}'),
        ]
        os.environ["MARI_HOUSE_COOLDOWN_SECONDS"] = "0"
        self.start_game()
        result = None

        def send(handler, turn):
            status, raw = result
            handler.respond(status, "application/json", raw)

        self.fake_reply(send)
        for result in cases:
            with self.subTest(result=result):
                visit = self.finished(self.send_mari())
                self.assertEqual((visit["outcome"], visit["award"]), ("no_answer", None))

    def test_4kb_limit_applies_with_and_without_content_length(self):
        os.environ["MARI_HOUSE_COOLDOWN_SECONDS"] = "0"
        self.start_game()
        mode = None

        def send(handler, turn):
            size, known_length = mode
            raw = b'{"action":"let_in"}'.ljust(size)
            handler.send_response(200)
            if known_length:
                handler.send_header("Content-Length", str(len(raw)))
            handler.end_headers()
            try:
                handler.wfile.write(raw)
            except OSError:
                pass

        self.fake_reply(send)
        for mode, expected in [((4096, True), "came_in"), ((4097, True), "no_answer"),
                               ((4097, False), "no_answer")]:
            with self.subTest(mode=mode):
                visit = self.finished(self.send_mari())
                self.assertEqual(visit["outcome"], expected)
                if expected == "no_answer":
                    self.assertIsNone(visit["award"])

    def test_redirect_is_not_followed_even_to_a_listed_house(self):
        target_hit = Event()

        def redirect(handler, turn):
            if handler.server is self.second:
                target_hit.set()
                return handler.respond_json(200, {"action": "let_in"})
            handler.send_response(307)
            handler.send_header("Location", self.entries[1]["base_url"] + "/door")
            handler.send_header("Content-Length", "0")
            handler.end_headers()

        self.fake_reply(redirect)
        self.start_game()
        visit = self.finished(self.send_mari())
        self.assertEqual((visit["outcome"], visit["award"]), ("no_answer", None))
        self.assertFalse(target_hit.is_set())

    def test_only_listed_house_ids_and_no_addresses_are_accepted(self):
        self.start_game()
        for value, expected in [
            ({"house": "missing"}, 404),
            ({"house": self.entries[0]["base_url"]}, 404),
            ({"house": []}, 404),
            ({"house": "kettle", "base_url": self.entries[1]["base_url"]}, 400),
        ]:
            self.assertEqual(self.api("POST", data=value)[0], expected)
        self.assertEqual(self.api()[2]["visits"], [])
        self.assertEqual(self.api(path=f"{HOUSE_VISITS}/999")[0], 404)

    def test_roster_requires_https_except_exact_ipv4_loopback(self):
        for url, allowed in [
            ("https://house.example", True), ("http://127.0.0.1:8080", True),
            ("http://localhost:8080", False), ("http://127.0.0.2", False),
            ("http://127.0.0.1@house.example", False), ("http://house.example", False),
            ("https://name@house.example", False), ("https://house.example?next=other", False),
        ]:
            with self.subTest(url=url):
                self.roster.write_text(json.dumps([{**self.entries[0], "base_url": url}]))
                if allowed:
                    self.assertIn("kettle", door.load_roster(self.roster))
                else:
                    with self.assertRaises(ValueError):
                        door.load_roster(self.roster)

    def test_empty_roster_and_documentation(self):
        self.roster.write_text("[]")
        self.start_game()
        self.assertEqual(self.api()[2], {"houses": [], "visits": []})
        self.assertEqual(self.api("POST", data={"house": "kettle"})[0], 404)
        doc = self.api(path="/llms.txt")[2]
        self.assertIn(b"POST /door", doc)
        self.assertIn(b'"last_reason":null', doc)
        self.assertIn("Contact the game’s author".encode(), doc)

    def test_cooldown_and_daily_limit_stick_in_sqlite(self):
        os.environ["MARI_DAILY_HOUSE_VISITS"] = "2"
        self.first.agent.reply = self.second.agent.reply = lambda turn: {"action": "let_in"}
        self.start_game()
        first_id = self.send_mari()
        self.finished(first_id)
        self.start_game()
        status, headers, payload = self.api("POST", data={"house": "kettle"})
        self.assertEqual((status, payload["error"]["code"]), (429, "house_cooldown"))
        self.assertIn(int(headers["Retry-After"]), range(599, 601))
        with self.game.store.write() as db:
            db.execute("UPDATE house_visits SET started_at = started_at - 600 WHERE id = ?", (first_id,))
        self.finished(self.send_mari())
        status, headers, payload = self.api("POST", data={"house": "committee"})
        self.assertEqual((status, payload["error"]["code"]), (429, "daily_house_visits"))
        self.assertIn(int(headers["Retry-After"]), range(1, 86401))
        with self.game.store.write() as db:
            db.execute("UPDATE house_visits SET day = '2000-01-01'")
        self.finished(self.send_mari("committee"))

    def test_default_daily_limit_and_newest_ten(self):
        os.environ["MARI_HOUSE_COOLDOWN_SECONDS"] = "0"
        self.first.agent.reply = lambda turn: {"action": "let_in"}
        self.start_game()
        ids = [self.finished(self.send_mari())["id"] for _ in range(40)]
        status, _, payload = self.api("POST", data={"house": "kettle"})
        self.assertEqual((status, payload["error"]["code"]), (429, "daily_house_visits"))
        self.assertEqual([visit["id"] for visit in self.api()[2]["visits"]], ids[-10:][::-1])
        self.assertEqual(self.detail(ids[0])["outcome"], "came_in")

    def test_concurrent_posts_admit_one_and_human_visit_can_play(self):
        at_door = Event()
        release = Event()
        self.addCleanup(release.set)

        def wait(turn):
            at_door.set()
            release.wait(3)
            return {"action": "let_in"}

        self.first.agent.reply = self.second.agent.reply = wait
        self.start_game()
        barrier = Barrier(8)

        def attempt(index):
            barrier.wait(timeout=3)
            return self.api("POST", data={"house": ("kettle", "committee")[index % 2]})

        with ThreadPoolExecutor(8) as pool:
            responses = list(pool.map(attempt, range(8)))
        self.assertEqual(sorted(response[0] for response in responses), [202] + [409] * 7)
        self.assertTrue(at_door.wait(2))
        visit_id = next(body["id"] for status, _, body in responses if status == 202)
        self.assertIsNone(self.detail(visit_id)["outcome"])
        status, _, human = self.api("POST", "/api/visits", {})
        self.assertEqual(status, 201)
        line = "The cook just scrubbed the floor."
        status, _, human = self.api("POST", f"/api/visits/{human['id']}/answer", {"line": line})
        self.assertEqual((status, human["feedback"]["text"]), (200, line))
        human_path = f"/api/visits/{human['id']}"
        self.assertEqual(self.api("POST", f"{human_path}/let-in", {})[0], 200)
        self.assertNotIn(line, json.dumps(self.api(path=human_path)[2]))
        release.set()
        self.finished(visit_id)

    def test_killed_game_keeps_partial_transcript_and_frees_slot_on_restart(self):
        reached_second_round = Event()
        release = Event()
        self.addCleanup(release.set)

        def answer(turn):
            if turn["round"] == 1:
                return self.rhyme_answer(turn)
            reached_second_round.set()
            release.wait(5)
            return {"action": "let_in"}

        self.first.agent.reply = answer
        self.second.agent.reply = lambda turn: {"action": "let_in"}
        source = (
            "from pathlib import Path; import sys; from play import PlayServer; "
            "server = PlayServer(0, Path(sys.argv[1]), roster_path=Path(sys.argv[2])); "
            "print(f'http://127.0.0.1:{server.server_port}'); server.serve_forever()"
        )
        command = ["-c", source, str(self.database), str(self.roster)]
        process, port = self.launch(command)
        status, _, accepted = self.request(port, "POST", HOUSE_VISITS, {"house": "kettle"})
        self.assertEqual(status, 202)
        self.assertTrue(reached_second_round.wait(3))
        path = f"{HOUSE_VISITS}/{accepted['id']}"
        partial = self.request(port, "GET", path)[2]
        self.assertIsNone(partial["outcome"])
        self.assertIn("answer", [event["kind"] for event in partial["events"]])
        process.kill()
        process.wait(timeout=3)
        release.set()

        _, port = self.launch(command)
        visit = self.request(port, "GET", path)[2]
        self.assertEqual((visit["outcome"], visit["award"]), ("interrupted", None))
        self.assertEqual(visit["events"][:-1], partial["events"])
        self.assertEqual(visit["events"][-1]["kind"], "interrupted")
        self.assertEqual(self.request(port, "POST", HOUSE_VISITS, {"house": "kettle"})[0], 429)
        self.assertEqual(self.request(port, "POST", HOUSE_VISITS, {"house": "committee"})[0], 202)


if __name__ == "__main__":
    unittest.main()
