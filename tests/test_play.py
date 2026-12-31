"""Drive the playable prototype through its loopback HTTP boundary."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from house import HouseAgent
from mari import match, rhyme
from play import PlayServer, ROOT, VisitStore


class DatabaseStartupTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(directory) / "visits.sqlite3"

    def test_corrupt_database_is_preserved_and_new_database_accepts_visits(self):
        damaged = b"not a SQLite database\n" * 20
        self.database.write_bytes(damaged)
        with self.assertLogs(level="WARNING") as log:
            store = VisitStore(self.database)
        backup, = self.database.parent.glob("visits.sqlite3.corrupt-*")
        self.assertEqual(backup.read_bytes(), damaged)
        self.assertEqual(len(log.output), 1)
        self.assertIn(str(backup), log.output[0])
        self.assertEqual(store.read_horse()["ornament_count"], 0)
        visit = store.create()
        self.assertEqual(store.read_or_act(visit["id"])["id"], visit["id"])

    def test_one_damaged_table_is_preserved_at_startup_and_fails_the_health_check(self):
        store = VisitStore(self.database)
        store.create()
        with closing(sqlite3.connect(self.database)) as db:
            size = db.execute("PRAGMA page_size").fetchone()[0]
            page = db.execute("SELECT rootpage FROM sqlite_master WHERE name = 'daily_usage'").fetchone()[0]
        with self.database.open("r+b") as file:
            file.seek((page - 1) * size)
            file.write(b"\xff" * size)
        with self.assertRaises(sqlite3.DatabaseError):
            store.check()
        with self.assertLogs(level="WARNING"):
            store = VisitStore(self.database)
        self.assertEqual(len(list(self.database.parent.glob("visits.sqlite3.corrupt-*"))), 1)
        store.check()
        store.create()

    def test_locked_database_is_left_in_place(self):
        store = VisitStore(self.database)
        visit = store.create()
        connect = sqlite3.connect
        with store.write(), patch("play.sqlite3.connect", side_effect=lambda path, **_: connect(path, timeout=0)):
            with self.assertRaises(sqlite3.OperationalError) as error:
                VisitStore(self.database)
        self.assertEqual(error.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
        self.assertEqual(list(self.database.parent.iterdir()), [self.database])
        self.assertEqual(store.read_or_act(visit["id"])["id"], visit["id"])

    def test_database_open_failure_preserves_the_path(self):
        self.database.mkdir()
        with self.assertRaises(sqlite3.OperationalError) as error:
            VisitStore(self.database)
        self.assertEqual(error.exception.sqlite_errorcode, sqlite3.SQLITE_CANTOPEN)
        self.assertTrue(self.database.is_dir())
        self.assertEqual(list(self.database.parent.iterdir()), [self.database])


class PlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.database = Path(directory.name) / "test.sqlite3"
        cls.server = cls.listen(cls.database)

    @classmethod
    def listen(cls, database):
        server = PlayServer(0, database)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 3)
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        return server

    def request(self, method, path, value=None, *, data=None, server=None):
        server = server or self.server
        if value is not None:
            data = json.dumps(value).encode()
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            connection.request(method, path, body=data,
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            payload = response.read()
            if response.getheader("Content-Type").startswith("application/json"):
                payload = json.loads(payload)
            return response.status, payload
        finally:
            connection.close()

    def start_visit(self):
        status, visit = self.request("POST", "/api/visits")
        self.assertEqual(status, 201)
        self.assertEqual(visit["state"], "awaiting_answer")
        self.assertEqual(visit["round"], 1)
        self.assertEqual([event["kind"] for event in visit["events"]], ["knock", "verse"])
        return visit, "/api/visits/" + visit["id"]

    def assert_error(self, response, status, code):
        actual_status, payload = response
        self.assertEqual(actual_status, status)
        self.assertEqual(set(payload), {"error"})
        self.assertEqual(payload["error"]["code"], code)
        self.assertTrue(payload["error"]["message"].endswith("."))

    def test_loss_uses_one_stumble_across_rounds_and_awards_one_ornament(self):
        visit, path = self.start_visit()
        before = visit["horse"]
        status, stumble = self.request("POST", path + "/answer", {"line": "Too short!"})
        self.assertEqual(status, 200)
        self.assertTrue(stumble["stumbled"])
        self.assertEqual(stumble["verse"], visit["verse"])
        self.assertEqual(stumble["feedback"]["reason"], "too_short")

        ending = self.server.store.bank["hints"][visit["verse"]["target"]][0]
        status, good = self.request("POST", path + "/answer", {"line": f"We just painted the {ending}!"})
        self.assertEqual(status, 200)
        self.assertEqual(good["round"], 2)
        self.assertTrue(good["stumbled"])

        status, loss = self.request("POST", path + "/answer", {"line": "Too short!"})
        self.assertEqual(status, 200)
        self.assertEqual((loss["state"], loss["outcome"], loss["reason"]),
                         ("over", "came_in", "out_of_excuses"))
        self.assertEqual(loss["ornament"], loss["award"]["id"])
        self.assertEqual(loss["horse"]["ornaments"], [*before["ornaments"], loss["award"]])
        self.assertEqual(loss["horse"]["losses"], before["losses"] + 1)
        self.assertTrue(loss["farewell"])

    def test_three_distinct_replies_win(self):
        visit, path = self.start_visit()
        before = visit["horse"]
        used = set()
        for round_number, excuse in enumerate(
            ["We just painted the", "The landlord is allergic to", "My granddad hid behind a"], 1
        ):
            target = visit["verse"]["target"]
            ending = next(word for word in self.server.store.bank["hints"][target] if word not in used)
            used.add(ending)
            status, visit = self.request("POST", path + "/answer", {"line": f"{excuse} {ending}!"})
            self.assertEqual(status, 200)
            self.assertEqual(visit["feedback"]["reason"], "perfect")
            self.assertEqual(len(visit["answers"]), round_number)
        self.assertEqual(visit["outcome"], "turned_away")
        self.assertEqual(visit["horse"]["wins"], before["wins"] + 1)
        self.assertEqual(visit["horse"]["losses"], before["losses"])
        self.assertIsNone(visit["award"])
        self.assertEqual(visit["events"][-1]["kind"], "turned_away")
        self.assertTrue(visit["farewell"])

    def test_let_in_and_next_visit_after_reopening_database(self):
        _, path = self.start_visit()
        status, visit = self.request("POST", path + "/let-in")
        self.assertEqual(status, 200)
        self.assertEqual((visit["outcome"], visit["reason"]), ("came_in", "invited"))
        self.assertEqual(visit["events"][-1]["text"], visit["ornament"])
        self.assertEqual(visit["answers"], [])
        reopened = self.listen(self.database)
        status, horse = self.request("GET", "/api/horse", server=reopened)
        self.assertEqual((status, horse), (200, visit["horse"]))
        status, other = self.request("POST", "/api/visits", server=reopened)
        self.assertEqual(status, 201)
        self.assertNotEqual(other["id"], visit["id"])
        self.assertEqual(other["horse"], horse)
        status, restored = self.request("GET", path, server=reopened)
        self.assertEqual(status, 200)
        self.assertEqual(restored["award"], visit["award"])

    def test_shape_limits_missing_visit_and_state_errors(self):
        _, path = self.start_visit()
        for value in ([], 42, {"line": []}, {"line": "two\nlines"}, {"line": "hey", "x": 1}):
            with self.subTest(value=value):
                status, payload = self.request("POST", path + "/answer", value)
                self.assertEqual(status, 400)
                self.assertIn("message", payload["error"])
        self.assert_error(self.request("POST", path + "/answer", data=b"{"), 400, "invalid_json")
        self.assert_error(self.request("POST", path + "/answer", {"line": "x" * 4096}),
                          400, "body_too_large")
        self.assert_error(self.request("POST", path + "/answer", {"line": "\ud800"}),
                          400, "invalid_text")
        self.assert_error(self.request("GET", "/api/visits/missing"), 404, "visit_not_found")
        status, visit = self.request("GET", path)
        self.assertEqual(status, 200)
        self.assertFalse(visit["stumbled"])
        self.assertEqual(len(visit["events"]), 2)
        self.assertEqual(self.request("POST", path + "/let-in")[0], 200)
        for action in ("answer", "let-in", "hint"):
            self.assert_error(self.request("POST", path + "/" + action), 409, "wrong_state")

    def test_hints_are_three_perfect_rhymes_recorded_by_round(self):
        initial, path = self.start_visit()
        self.assertEqual(initial["hints"], [])
        status, visit = self.request("POST", path + "/hint")
        self.assertEqual(status, 200)
        self.assertFalse(visit["stumbled"])
        self.assertEqual(visit["events"], initial["events"])
        self.assertEqual(len(visit["hints"]), 1)
        hint = visit["hints"][0]
        self.assertEqual(hint["round"], 1)
        self.assertEqual(len(set(hint["words"])), 3)
        for word in hint["words"]:
            self.assertEqual(self.server.store.lexicon.verdict(visit["verse"]["target"], word),
                             "perfect")
        self.assertEqual(self.request("GET", path)[1]["hints"], visit["hints"])

    def test_repeated_hints_return_the_first_record_for_each_round(self):
        _, path = self.start_visit()
        first = self.request("POST", path + "/hint")[1]
        with ThreadPoolExecutor(4) as pool:
            repeats = list(pool.map(lambda _: self.request("POST", path + "/hint"), range(4)))
        for status, repeat in repeats:
            self.assertEqual(status, 200)
            self.assertEqual(repeat["hints"], first["hints"])
        word = first["hints"][0]["words"][0]
        self.assertEqual(self.request("POST", path + "/answer", {"line": f"We waxed the {word}."})[0], 200)
        status, second = self.request("POST", path + "/hint")
        self.assertEqual(status, 200)
        self.assertEqual([hint["round"] for hint in second["hints"]], [1, 2])

    def test_hint_and_invite_check_after_when_supplied(self):
        initial, path = self.start_visit()
        after = initial["events"][-1]["number"]
        status, turn = self.request("POST", path + "/answer", {"line": "Too short", "after": after})
        self.assertEqual(status, 200)
        for action in ("hint", "let-in"):
            self.assert_error(self.request("POST", f"{path}/{action}", {"after": after}),
                              409, "stale_turn")
            self.assert_error(self.request("POST", f"{path}/{action}", {"after": False}),
                              400, "invalid_after")
        self.assertEqual(self.request("GET", path)[1]["hints"], [])
        after = turn["events"][-1]["number"]
        self.assertEqual(self.request("POST", path + "/hint", {"after": after})[0], 200)
        self.assertEqual(self.request("POST", path + "/let-in", {"after": after})[1]["outcome"], "came_in")
        self.assert_error(self.request("POST", path + "/hint", {"after": after}), 409, "stale_turn")

    def test_free_retries_share_a_limit_and_reset_for_the_next_song(self):
        initial, path = self.start_visit()
        for index in range(6):
            line = "We have run out of zzqzx." if index % 2 == 0 else "The scarf is " + 160 * "a"
            status, visit = self.request("POST", path + "/answer", {"line": line})
            self.assertEqual(status, 200)
            self.assertEqual(visit["stumbled"], index == 5)
        self.assertEqual(visit["feedback"]["reason"], "retry_limit")
        self.assertIn("five free retries", visit["feedback"]["help"])
        word = self.server.store.bank["hints"][initial["verse"]["target"]][0]
        self.assertEqual(self.request("POST", path + "/answer", {"line": f"We waxed the {word}."})[1]["round"], 2)
        for _ in range(5):
            status, visit = self.request("POST", path + "/answer", {"line": "We have run out of zzqzx."})
            self.assertEqual((status, visit["feedback"]["reason"], visit["outcome"]), (200, "unknown_word", None))
        status, visit = self.request("POST", path + "/answer", {"line": "We have run out of zzqzx."})
        self.assertEqual((status, visit["feedback"]["reason"], visit["outcome"]),
                         (200, "retry_limit", "came_in"))

    def test_free_retries_and_politeness_use_referee_rules(self):
        _, path = self.start_visit()
        for line, reason in [
            ("Your scarf is very audibly zzqzx", "unknown_word"),
            ("Your scarf is very " + 150 * "a" + " fine", "too_long"),
        ]:
            status, visit = self.request("POST", path + "/answer", {"line": line})
            self.assertEqual(status, 200)
            self.assertFalse(visit["stumbled"])
            self.assertEqual(visit["feedback"]["reason"], reason)
            self.assertIsNone(visit["events"][-1]["text"])
        status, visit = self.request("POST", path + "/answer", {"line": "This is a shit rhyme"})
        self.assertEqual(status, 200)
        self.assertEqual(visit["outcome"], "stopped")
        self.assertIsNone(visit["award"])
        self.assertNotIn("shit", json.dumps(visit))

    def test_expiry_is_committed_on_a_conflicting_action(self):
        visit, path = self.start_visit()
        with sqlite3.connect(self.database) as db:
            record = json.loads(db.execute("SELECT record FROM visits WHERE id = ?", (visit["id"],)).fetchone()[0])
            record["match"]["last_at"] -= 601
            db.execute("UPDATE visits SET record = ? WHERE id = ?", (json.dumps(record), visit["id"]))
        self.assert_error(self.request("POST", path + "/let-in"), 409, "wrong_state")
        status, expired = self.request("GET", path)
        self.assertEqual(status, 200)
        self.assertEqual(expired["outcome"], "expired")
        self.assertEqual(expired["events"][-1]["kind"], "expired")

    def test_simultaneous_invites_commit_once(self):
        before, path = self.start_visit()
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(self.request, "POST", path + "/let-in") for _ in range(2)]
        self.assertEqual(sorted(future.result()[0] for future in requests), [200, 409])
        status, horse = self.request("GET", "/api/horse")
        self.assertEqual(status, 200)
        self.assertEqual(horse["losses"], before["horse"]["losses"] + 1)

    def test_only_static_files_are_served(self):
        status, html = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Mari", html)
        self.assertEqual(self.request("GET", "/static/play.js")[0], 200)
        for path in ("/data/bank.json", "/static/../play.py", "/static/%2e%2e/docs/referee.md", "/static/"):
            with self.subTest(path=path):
                self.assert_error(self.request("GET", path), 404, "not_found")


class PageTests(unittest.TestCase):
    def test_neighbour_copy_describes_watching_a_separate_game(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Pick an AI neighbour and watch Mari try to talk her way in. Your game stays open.", html)
        self.assertNotIn("Your own visit stays open.", html)

    def test_initial_rules_explain_word_minimum_and_scoring(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Use at least four words. End on a rhyme for <strong>“door”</strong>. "
                      "Three rhymes bolt the door. Two misses and she's in.", html)
        self.assertNotIn("Any excuse will do", html)

    def test_night_visit_completion_refreshes_the_horse_and_count(self):
        script = (ROOT / "static" / "house-visits.js").read_text(encoding="utf-8")
        self.assertRegex(script, r'activePoll = undefined;[\s\S]*?\{visits\}, horse\].*request\("/api/horse"\)')
        self.assertIn("renderHorse(horse);", script)
        game = (ROOT / "static" / "play.js").read_text(encoding="utf-8")
        self.assertIn("const count = horse.ornament_count;", game)
        self.assertIn('byId("ornament-count").textContent = `${count}', game)
        self.assertIn('id="ornament-count"', (ROOT / "static" / "index.html").read_text(encoding="utf-8"))

    def test_history_restores_focus_by_visit_id(self):
        script = (ROOT / "static" / "house-visits.js").read_text(encoding="utf-8")
        self.assertIn("list.contains(active) ? active.dataset.visitId", script)
        self.assertIn("button.dataset.visitId === focusedId", script)
        self.assertRegex(script, r"replaceChildren\(\.\.\.entries\);\s+focusedButton\?\.focus")

    def test_turn_actions_send_after_and_new_song_is_announced_with_verdict(self):
        script = (ROOT / "static" / "play.js").read_text(encoding="utf-8")
        self.assertRegex(script, r'"POST", \{\s*\.\.\.data, after: visit.events.length')
        self.assertIn('announce(text, tone, nextVerse);', script)
        self.assertIn('${verse.line1} ${verse.line2}', script)
        self.assertRegex(script, r"feedbackBox.textContent = text;[\s\S]*?feedbackBox.append\(song\)")

    def test_start_isolates_storage_errors_from_loading_and_rendering_a_visit(self):
        script = (ROOT / "static" / "play.js").read_text(encoding="utf-8")
        for method in ("getItem", "setItem"):
            self.assertRegex(script, rf"try \{{ [^\n]*sessionStorage\.{method}\(.*\); \}} catch \{{\}}")


class BankTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bank = json.loads((ROOT / "data" / "bank.json").read_text(encoding="utf-8"))
        cls.lexicon = rhyme.load(ROOT / "data" / "cmudict.dict")

    def test_edited_lines_keep_their_rhyme_targets(self):
        edits = {
            "Let me come in and I'll tiptoe down the hall!": "hall",
            "Unbolt the door. Show me what jam you can spare!": "spare",
            "Unbolt the door and let me in for a bite!": "bite",
        }
        verses = {second: first for first, second in self.bank["verses"]}
        for line, target in edits.items():
            with self.subTest(line=line):
                self.assertEqual(rhyme.last_word(line), target)
                self.assertIn(self.lexicon.verdict(rhyme.last_word(verses[line]), target), rhyme.RHYMES)
        self.assertIn("I know when I'm outsung. Mind the crumbs for me!",
                      self.bank["farewells"]["turned_away"])

    def test_kettle_can_quote_any_deliberate_miss_as_a_password(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        with patch.dict(os.environ, {}, clear=True):
            house = HouseAgent("The Kettle", Path(directory) / "house.sqlite3")
        with patch("house.random.Random") as random:
            random.return_value.random.return_value = 0.2
            for target in ("coat", "too", "bite"):
                with self.subTest(target=target):
                    reply = house.reply({"visit_id": "1", "round": 2, "last_reason": None,
                                         "must_rhyme_with": target, "used_lines": []})
                    self.assertEqual(reply, {"action": "answer",
                                             "line": f"We only open up for the password ‘{target}’."})
                    verse = next(match.Verse(*lines, "bank") for lines in self.bank["verses"]
                                 if rhyme.last_word(lines[1]) == target)
                    current, _ = match.new("1", house.name, verse, self.lexicon, 0)
                    _, (miss,) = match.answer(current, reply["line"], self.lexicon, set(), 1)
                    self.assertEqual(miss.reason, "same_word")

    def test_every_verse_is_short_and_has_a_usable_rhyme_target(self):
        verses = self.bank["verses"]
        self.assertGreaterEqual(len(verses), 30)
        targets = Counter()
        authored_lines = set()
        for verse in verses:
            with self.subTest(verse=verse):
                first, second = verse
                for line in verse:
                    self.assertIsInstance(line, str)
                    self.assertTrue(line.strip())
                    self.assertLessEqual(len(line), 90)
                    self.assertNotIn("\n", line)
                    self.assertNotIn(line, authored_lines)
                    authored_lines.add(line)
                ending, target = map(rhyme.last_word, verse)
                targets[target] += 1
                self.assertTrue(self.lexicon.known(target))
                self.assertIn(self.lexicon.verdict(ending, target), rhyme.RHYMES)
                self.assertEqual(len(self.lexicon.rhymes(target, 15)), 15)
                hints = self.bank["hints"][target]
                self.assertEqual(len(set(hints)), 3)
                self.assertTrue(all(self.lexicon.verdict(word, target) == "perfect" for word in hints))
        self.assertEqual(set(targets), set(self.bank["hints"]))
        self.assertLessEqual(max(targets.values()), 2)
        self.assertNotIn(True, [
            rhyme.last_word(first[1]) == rhyme.last_word(second[1])
            for first, second in zip(verses, [*verses[1:], verses[0]])
        ])

    def test_farewells_help_and_ornament_art_cover_the_game(self):
        for outcome in ("turned_away", "came_in"):
            lines = self.bank["farewells"][outcome]
            self.assertEqual(len(set(lines)), 8)
            self.assertTrue(all(line.strip() and "\n" not in line for line in lines))
        for reason in ("not_polite", "too_short", "too_long", "unknown_word", "same_word",
                       "used_word", "used_excuse", "no_rhyme"):
            self.assertTrue(self.bank["help"][reason].strip())
        ornaments = self.bank["ornaments"]
        self.assertEqual(len({item["id"] for item in ornaments}), 16)
        self.assertEqual(len(ornaments), 16)
        for ornament in ornaments:
            self.assertTrue(ornament["name"].strip())
            self.assertTrue(ornament["story"].strip())
            self.assertNotIn("\n", ornament["story"])
            asset = ROOT / "static" / "themes" / "bargain" / "ornaments" / (ornament["id"] + ".webp")
            self.assertLessEqual(asset.stat().st_size, 400_000)


if __name__ == "__main__":
    unittest.main()
