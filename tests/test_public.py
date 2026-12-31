"""Verify the public HTTP boundary and erasure against a real SQLite file."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, redirect_stderr
from http.client import HTTPConnection
from io import StringIO
import json
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
from threading import Event, Thread, current_thread
import time
import unittest
from unittest.mock import patch

from mari import door, rhyme
from house import HouseServer
from play import ApiError, HouseVisits, PlayServer, ROOT, VisitStore


class PublicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lexicon = rhyme.load(ROOT / "data" / "cmudict.dict")

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch("play.rhyme.load", return_value=self.lexicon))
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(directory) / "visits.sqlite3"

    def start(self, host="0.0.0.0"):
        self.server = self.enterContext(PlayServer(0, self.database, host=host))
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, headers=None, body=None):
        with closing(HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)) as connection:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.headers, json.loads(response.read())

    def test_public_diagnostics_expose_only_names_and_omit_access_logs(self):
        logs = StringIO()
        with redirect_stderr(logs):
            self.start()
            status, _, health = self.request("GET", "/healthz")
            self.assertEqual((status, health), (200, {"ok": True}))
            status, _, data = self.request("GET", "/api/peer-headers?private-path", {
                "Fly-Client-IP": "192.0.2.1", "X-Forwarded-For": "192.0.2.2",
                "Other-Header": "192.0.2.3",
            })
        self.assertEqual((status, data), (200, {"names": ["Fly-Client-IP", "X-Forwarded-For"]}))
        self.assertEqual(logs.getvalue(), "")

    def test_link_preview_uses_the_first_public_address(self):
        os.environ["MARI_PUBLIC_ORIGIN"] = "https://mari.example, https://play.example"
        self.start()
        with closing(HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)) as connection:
            connection.request("GET", "/")
            page = connection.getresponse().read().decode()
            self.assertIn('property="og:url" content="https://mari.example/"', page)
            self.assertIn('property="og:image" content="https://mari.example/static/share.jpg"', page)
            connection.request("GET", "/static/share.jpg")
            response = connection.getresponse()
            self.assertEqual((response.status, response.getheader("Content-Type")), (200, "image/jpeg"))
            self.assertTrue(response.read().startswith(b"\xff\xd8"))

    def test_origin_is_exact_when_configured(self):
        os.environ["MARI_PUBLIC_ORIGIN"] = "https://mari.example/"
        self.start()
        for headers, expected in (
            ({"Origin": "null"}, 403), ({"Origin": "https://mari.example.evil"}, 403),
            ({"Origin": "https://mari.example/"}, 403),
            ({"Origin": "https://mari.example", "Sec-Fetch-Site": "cross-site"}, 201),
            ({}, 201),
        ):
            with self.subTest(headers=headers):
                status, _, body = self.request("POST", "/api/visits", headers)
                self.assertEqual(status, expected)
                self.assertNotIn("this computer", json.dumps(body))

    def test_fetch_site_is_used_without_public_origin(self):
        self.start()
        status, _, _ = self.request("POST", "/api/visits", {"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        status, _, _ = self.request("POST", "/api/visits", {"Origin": "https://any.example"})
        self.assertEqual(status, 201)

    def test_multiple_public_origins(self):
        os.environ["MARI_PUBLIC_ORIGIN"] = " https://Mari.Example:443/ , https://play.example/ "
        self.start()
        for origin in ("https://mari.example", "https://play.example", "https://other.example"):
            with self.subTest(origin=origin):
                expected = 403 if "other" in origin else 201
                self.assertEqual(self.request("POST", "/api/visits", {"Origin": origin})[0], expected)

    def test_bad_public_origin_stops_startup(self):
        os.environ["MARI_PUBLIC_ORIGIN"] = "https://mari.example/play"
        with self.assertRaisesRegex(ValueError, "MARI_PUBLIC_ORIGIN"):
            self.start()

    def test_house_cooldown_points_to_latest_completed_visit_beyond_recent_history(self):
        self.start()
        self.server.house_visits.houses["kettle"] = door.House(
            "kettle", "The Kettle", "http://127.0.0.1:8080", "A light is on.")
        stamp = time.time() - 30
        record = json.dumps({"events": [{"kind": "knock"}], "reason": None})
        rows = [
            ("kettle" if index < 2 else "other", "The Kettle" if index < 2 else "Other",
             "2000-01-01", stamp + index, stamp + index + 1, "turned_away", record)
            for index in range(13)
        ]
        with self.server.store.write() as db:
            db.executemany("""
                INSERT INTO house_visits (house_id, house_name, day, started_at, finished_at, outcome, record)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, rows)
        _, _, history = self.request("GET", "/api/house-visits")
        self.assertTrue(all(visit["house"]["id"] == "other" for visit in history["visits"]))
        status, headers, payload = self.request("POST", "/api/house-visits", body='{"house":"kettle"}')
        self.assertEqual((status, payload["error"]["code"], payload["error"]["visit_id"]),
                         (429, "house_cooldown", 2))
        self.assertGreater(int(headers["Retry-After"]), 0)
        status, _, visit = self.request("GET", "/api/house-visits/2")
        self.assertEqual((status, visit["house"]["name"], visit["outcome"]),
                         (200, "The Kettle", "turned_away"))

    def test_post_limit_spans_all_post_routes_and_resets_after_a_minute(self):
        os.environ["MARI_POSTS_PER_MINUTE"] = "2"
        os.environ["MARI_PUBLIC_ORIGIN"] = "https://mari.example"
        self.start()
        status, _, visit = self.request("POST", "/api/visits")
        self.assertEqual(status, 201)
        path = f"/api/visits/{visit['id']}"
        self.assertEqual(self.request("POST", "/api/no-such-route")[0], 404)
        self.assertEqual(self.request("POST", "/api/horse")[0], 405)
        self.assertEqual(self.request("POST", "/api/visits", {"Origin": "null"})[0], 403)
        self.assertEqual(self.request("POST", "/api/visits", body=b"{")[0], 400)
        self.assertEqual(self.request("POST", path + "/answer", body=b'{"line":false}')[0], 400)
        self.assertEqual(self.request("POST", path + "/hint")[0], 200)
        self.assertEqual(self.request("POST", path + "/hint")[0], 200)
        status, headers, body = self.request("POST", "/api/visits")
        self.assertEqual((status, body["error"]["code"]), (429, "post_limit"))
        self.assertIn(int(headers["Retry-After"]), range(1, 61))
        self.assertEqual(self.request("GET", "/api/horse")[0], 200)
        with patch("play.time.monotonic", return_value=time.monotonic() + 60):
            self.assertEqual(self.request("POST", "/api/visits")[0], 201)

    def test_visit_post_limit_leaves_room_for_other_visits(self):
        os.environ["MARI_POSTS_PER_MINUTE"] = "23"
        self.start()
        _, _, first = self.request("POST", "/api/visits")
        _, _, second = self.request("POST", "/api/visits")
        path = f"/api/visits/{first['id']}"
        for round_number in range(1, 4):
            status, _, visit = self.request("POST", path + "/hint")
            self.assertEqual((status, visit["round"]), (200, round_number))
            for _ in range(5):
                status, _, visit = self.request("POST", path + "/answer",
                                                body=b'{"line":"We have run out of zzqzx."}')
                self.assertEqual(status, 200)
            if round_number < 3:
                word = visit["hints"][-1]["words"][0]
                line = ("We repainted our porch near the" if round_number == 1
                        else "The badger left his broom by the")
                status, _, _ = self.request("POST", path + "/answer",
                                            body=json.dumps({"line": f"{line} {word}."}))
                self.assertEqual(status, 200)
        status, headers, payload = self.request("POST", path + "/let-in")
        self.assertEqual(status, 429)
        self.assertEqual(payload["error"]["code"], "visit_post_limit")
        self.assertIn(int(headers["Retry-After"]), range(1, 61))
        self.assertEqual(self.request("POST", f"/api/visits/{second['id']}/let-in")[0], 200)
        with patch("play.time.monotonic", return_value=time.monotonic() + 60):
            self.assertEqual(self.request("POST", path + "/let-in")[0], 200)

    def test_daily_visit_cap_is_atomic_and_persistent(self):
        os.environ["MARI_DAILY_VISITS"] = "2"
        self.start()
        with ThreadPoolExecutor(8) as pool:
            replies = list(pool.map(lambda _: self.request("POST", "/api/visits"), range(8)))
        self.assertEqual(sorted(status for status, _, _ in replies), [201] * 2 + [429] * 6)
        for status, headers, body in replies:
            if status == 429:
                self.assertEqual(body["error"]["code"], "daily_visits")
                self.assertIn(int(headers["Retry-After"]), range(1, 86401))
        reopened = VisitStore(self.database)
        with self.assertRaisesRegex(ApiError, "The door is closed for today"):
            reopened.create()
        with reopened.write() as db:
            db.execute("UPDATE daily_usage SET day = '2000-01-01'")
        self.assertEqual(reopened.create()["state"], "awaiting_answer")

    def test_connection_cap_rejects_without_waiting_for_headers(self):
        os.environ["MARI_MAX_CONNECTIONS"] = "1"
        self.start()
        with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=2) as first:
            first.sendall(b"GET /healthz HTTP/1.1\r\n")
            status, headers, body = self.request("GET", "/healthz")
            self.assertEqual((status, headers["Retry-After"], body["error"]["code"]),
                             (503, "1", "server_busy"))
            first.sendall(b"Host: localhost\r\n\r\n")
            with first.makefile("rb") as response:
                self.assertIn(b"200 OK", response.read())
        self.assertTrue(self.server.connections.acquire(timeout=2))
        self.server.connections.release()
        self.assertEqual(self.request("GET", "/healthz")[0], 200)

    def test_headers_and_body_share_one_absolute_read_deadline(self):
        self.start()
        with patch("play.REQUEST_TIMEOUT", 0.5):
            with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=2) as conn:
                sent = time.monotonic()
                conn.sendall(b"POST /api/visits HTTP/1.1\r\nHost: localhost\r\n")
                time.sleep(0.3)
                conn.sendall(b"Content-Length: 2\r\n\r\n{")
                received = conn.recv(4096)
                self.assertIn(b"400 Bad Request", received)
                self.assertLess(time.monotonic() - sent, 0.7)
            with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=2) as conn:
                conn.sendall(b"GET /healthz HTTP/1.1\r\n")
                self.assertEqual(conn.recv(4096), b"")

    def answer(self, store, first):
        word = store.bank["hints"][first["verse"]["target"]][0]
        line = f"The marionette hides a lantern by the {word}."
        turn = store.read_or_act(first["id"], "answer", json.dumps({"line": line}).encode())
        self.assertEqual(turn["feedback"]["text"], line)
        return line

    def test_ending_response_keeps_words_but_database_and_later_get_are_redacted(self):
        store = VisitStore(self.database)
        first = store.create()
        private = self.answer(store, first)
        store.read_or_act(first["id"], "answer", b'{"line":"My wallpaper sailed to the stairs."}')
        end = store.read_or_act(first["id"], "let-in")
        self.assertEqual(end["answers"], (private,))
        self.assertEqual(end["outcome"], "came_in")
        later = store.read_or_act(first["id"])
        self.assertEqual(later["answers"], (None,))
        self.assertIsNone(later["feedback"])
        events = {event["kind"]: event for event in later["events"]}
        self.assertIsNone(events["answer"]["text"])
        self.assertIsNone(events["stumble"]["text"])
        self.assertEqual(events["came_in"]["text"], end["ornament"])
        self.assertTrue(events["verse"]["text"])
        self.assertNotIn(b"marionette hides a lantern", self.database.read_bytes())
        self.assertNotIn(b"wallpaper sailed", self.database.read_bytes())

    def test_new_visit_takes_expired_visit_out_and_erases_lines(self):
        store = VisitStore(self.database)
        first = store.create()
        text = self.answer(store, first)
        with closing(sqlite3.connect(self.database)) as db, db:
            record = json.loads(db.execute("SELECT record FROM visits WHERE id = ?", (first["id"],)).fetchone()[0])
            record["match"]["last_at"] -= 601
            db.execute("UPDATE visits SET record = ? WHERE id = ?", (json.dumps(record), first["id"]))
        store.create()
        with store.read() as db:
            outcome, record = db.execute("SELECT outcome, record FROM visits WHERE id = ?",
                                         (first["id"],)).fetchone()
        self.assertEqual(outcome, "expired")
        saved = json.loads(record)
        self.assertEqual(saved["match"]["answers"], [None])
        self.assertEqual(saved["events"][-1]["kind"], "expired")
        self.assertNotIn(text, record)

    def age(self, db, visit_id):
        record = json.loads(db.execute("SELECT record FROM visits WHERE id = ?", (visit_id,)).fetchone()[0])
        record["match"]["last_at"] -= 601
        db.execute("UPDATE visits SET record = ? WHERE id = ?", (json.dumps(record), visit_id))

    def test_server_expires_idle_visits_at_startup(self):
        store = VisitStore(self.database)
        first = store.create()
        line = self.answer(store, first)
        with store.write() as db:
            self.age(db, first["id"])
        self.start()
        with store.read() as db:
            outcome, record = db.execute("SELECT outcome, record FROM visits").fetchone()
        self.assertEqual(outcome, "expired")
        self.assertNotIn(line, record)

    def test_idle_sweep_recovers_from_a_database_lock_and_stops_on_close(self):
        locked = Event()
        with patch("play.SWEEP_INTERVAL", 0.03, create=True), PlayServer(0, self.database) as server:
            store = server.store
            visit = store.create()
            line = self.answer(store, visit)
            write = store.write

            @contextmanager
            def try_write():
                try:
                    with write(timeout=0) as db:
                        yield db
                except sqlite3.Error:
                    locked.set()
                    raise

            with self.assertLogs(level="WARNING"), write() as db:
                self.age(db, visit["id"])
                with patch.object(store, "write", side_effect=try_write):
                    self.assertTrue(locked.wait(2))
            self.assertTrue(server.sweeper.daemon)
            deadline = time.monotonic() + 2
            while True:
                with store.read() as db:
                    outcome, record = db.execute("SELECT outcome, record FROM visits").fetchone()
                if outcome or time.monotonic() >= deadline:
                    break
                time.sleep(0.01)
            self.assertEqual(outcome, "expired")
            self.assertNotIn(line, record)
        self.assertFalse(server.sweeper.is_alive())

    def test_startup_switches_existing_wal_database_to_delete(self):
        VisitStore(self.database)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode = WAL").fetchone()[0], "wal")
        self.start()
        with self.server.store.write() as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            self.assertEqual(db.execute("PRAGMA secure_delete").fetchone()[0], 1)
        self.assertFalse(Path(str(self.database) + "-wal").exists())

    def test_house_post_limit_counts_only_valid_knocks(self):
        os.environ["MARI_POSTS_PER_MINUTE"] = "1"
        with HouseServer(0, "The Kettle", self.database) as self.server:
            thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            try:
                self.assertEqual(self.request("POST", "/door", body=b"{}")[0], 400)
                turn = {"visit_id": "1", "round": 1, "verse": ["Feet on the floor.", "At the door."],
                        "must_rhyme_with": "door", "used_lines": [], "last_reason": None}
                self.assertEqual(self.request("POST", "/door", body=json.dumps(turn))[0], 200)
                self.assertEqual(self.request("POST", "/door", body=json.dumps(turn))[0], 429)
            finally:
                self.server.shutdown()
                thread.join(2)

    def test_next_night_visit_recovers_an_unfinished_row_after_the_worker_dies(self):
        os.environ["MARI_HOUSE_COOLDOWN_SECONDS"] = "0"
        roster = self.database.with_name("houses.json")
        roster.write_text(json.dumps([{
            "id": "kettle", "name": "The Kettle", "base_url": "http://127.0.0.1:8080",
            "intro": "The kettle keeps a light on.",
        }]))
        store = VisitStore(self.database)
        visits = HouseVisits(store, roster)
        knocked = Event()
        workers = []
        write = store.write

        def knock(*_args):
            workers.append(current_thread())
            knocked.set()
            return {"action": "let_in"}

        def locked_write(*args, **kwargs):
            if workers and current_thread() is workers[0]:
                raise sqlite3.OperationalError("database is locked")
            return write(*args, **kwargs)

        with (patch.object(visits.client, "knock", side_effect=knock),
              patch.object(store, "write", side_effect=locked_write),
              self.assertLogs(level="ERROR")):
            first = visits.start("kettle")["id"]
            self.assertTrue(knocked.wait(2))
            workers[0].join(2)
        self.assertFalse(workers[0].is_alive())
        stranded = visits.detail(first)
        self.assertIsNone(stranded["outcome"])
        knocked.clear()
        with patch.object(visits.client, "knock", side_effect=knock):
            second = visits.start("kettle")["id"]
            self.assertTrue(knocked.wait(2))
            workers[1].join(2)
        recovered = visits.detail(first)
        self.assertEqual(recovered["outcome"], "interrupted")
        self.assertEqual(recovered["events"][:-1], stranded["events"])
        self.assertEqual(visits.detail(second)["outcome"], "came_in")

    def test_keep_words_is_local_and_default_reopen_erases_retained_records(self):
        with self.assertRaisesRegex(ValueError, "--keep-words requires"):
            PlayServer(0, self.database, host="0.0.0.0", keep_words=True)
        store = VisitStore(self.database, keep_words=True)
        first = store.create()
        line = self.answer(store, first)
        store.read_or_act(first["id"], "let-in")
        self.assertEqual(store.read_or_act(first["id"])["answers"], (line,))
        default = VisitStore(self.database)
        self.assertEqual(default.read_or_act(first["id"])["answers"], (None,))

    def test_preexisting_database_preserves_award_and_scrubs_saved_feedback(self):
        old = Path(self.database).with_name("old.sqlite3")
        store = VisitStore(old, keep_words=True)
        first = store.create()
        line = self.answer(store, first)
        finish = store.read_or_act(first["id"], "let-in")
        with store.read() as db:
            record = json.loads(db.execute("SELECT record FROM visits").fetchone()[0])
        record["feedback"] = {"text": line, "ending": line.split()[-1]}
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("CREATE TABLE visits (id TEXT PRIMARY KEY, record TEXT, outcome TEXT, ornament TEXT)")
            db.execute("INSERT INTO visits VALUES (?, ?, ?, ?)",
                       (first["id"], json.dumps(record), finish["outcome"], finish["ornament"]))
        reopened = VisitStore(self.database)
        self.assertEqual(reopened.read_horse()["ornaments"], [finish["award"]])
        with reopened.read() as db:
            saved, awarded_at = db.execute("SELECT record, ornament_at FROM visits").fetchone()
        self.assertEqual(awarded_at, finish["last_at"])
        self.assertNotIn(line, saved)
        self.assertNotIn("feedback", json.loads(saved))

    def test_ornaments_show_48_most_recent_awards_in_pin_order(self):
        store = VisitStore(self.database)
        visits = [store.create() for _ in range(52)]
        awards = [store.read_or_act(visit["id"], "let-in")["award"] for visit in reversed(visits)]
        horse = store.read_horse()
        self.assertEqual((horse["ornament_count"], horse["losses"]), (52, 52))
        self.assertEqual(horse["ornaments"], awards[-48:])
