"""Regression tests for the prototype's loopback HTTP boundary."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import http.client
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Thread
import unittest

from play import PlayServer


class HardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = cls.enterClassContext(tempfile.TemporaryDirectory())
        cls.database = Path(directory) / "hardening.sqlite3"
        cls.server = cls.enterClassContext(PlayServer(0, cls.database))
        thread = Thread(target=cls.server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 3)
        cls.addClassCleanup(cls.server.shutdown)

    def post(self, path, value=None):
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port,
                                                timeout=8)) as connection:
            connection.request("POST", path, None if value is None else json.dumps(value))
            response = connection.getresponse()
            return response.status, json.loads(response.read())

    def get(self, path):
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port,
                                                timeout=8)) as connection:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, response.headers, json.loads(response.read())

    def test_horse_read_during_reserved_write(self):
        expected_status, _, expected = self.get("/api/horse")
        self.assertEqual(expected_status, 200)
        with closing(sqlite3.connect(self.database)) as writer, writer:
            writer.execute("BEGIN IMMEDIATE")
            status, _, payload = self.get("/api/horse")
        self.assertEqual((status, payload), (200, expected))

    def test_simultaneous_answers_to_one_turn_count_once(self):
        # A repeated or parallel reply must not become a miss on a verse nobody has seen.
        for line in ("Too short", "We just polished the {}"):
            with self.subTest(line=line):
                _, visit = self.post("/api/visits")
                path = f"/api/visits/{visit['id']}"
                _, visit = self.post(path + "/hint")
                line = line.format(visit["hints"][0]["words"][0])
                body = {"line": line, "after": len(visit["events"])}
                with ThreadPoolExecutor(8) as pool:
                    replies = list(pool.map(lambda _: self.post(path + "/answer", body), range(8)))
                self.assertEqual(sorted(status for status, _ in replies), [200] + [409] * 7)
                self.assertEqual({payload["error"]["code"] for status, payload in replies
                                  if status == 409}, {"stale_turn"})
                _, _, now = self.get(path)
                self.assertEqual(now["state"], "awaiting_answer")
                played = [e for e in now["events"] if e["kind"] in {"answer", "stumble"}]
                self.assertEqual(len(played), 1)

    def test_after_must_be_an_event_number(self):
        _, visit = self.post("/api/visits")
        for after in ("2", True, 1.5):
            with self.subTest(after=after):
                status, payload = self.post(f"/api/visits/{visit['id']}/answer",
                                            {"line": "Too short", "after": after})
                self.assertEqual((status, payload["error"]["code"]), (400, "invalid_after"))

    def test_responses_omit_server_software_banner(self):
        for path, expected_status in (("/api/horse", 200), ("/api/missing", 404)):
            with self.subTest(path=path):
                status, headers, payload = self.get(path)
                self.assertEqual(status, expected_status)
                if status == 404:
                    self.assertEqual(payload, {
                        "error": {"code": "not_found",
                                  "message": "Open the door or use a supported API route."},
                    })
                self.assertIn("Date", headers)
                self.assertNotIn("Server", headers)
