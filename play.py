"""Serve the local Rhyme or Let Me In prototype."""

import argparse
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from mari import match, mcp, rhyme


ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
BODY_LIMIT = 4096
VISIT_ROUTE = re.compile(r"/api/visits/([^/]+)(?:/(answer|let-in|hint))?")
BLOCKED = frozenset({"asshole", "bitch", "cunt", "dick", "fuck", "fucking", "shit"})


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


class VisitStore:
    def __init__(self, database):
        self.database = database
        self.lexicon = rhyme.load(ROOT / "data" / "cmudict.dict")
        self.bank = json.loads((ROOT / "data" / "bank.json").read_text(encoding="utf-8"))
        self.verses = tuple(match.Verse(*lines, "bank") for lines in self.bank["verses"])
        self.ornaments = {entry["id"]: entry for entry in self.bank["ornaments"]}
        with self.write() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS visits (
                    id TEXT PRIMARY KEY,
                    record TEXT NOT NULL,
                    outcome TEXT,
                    ornament TEXT
                )
            """)

    @contextmanager
    def write(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def verse(self, index):
        return self.verses[index % len(self.verses)]

    def horse(self, db):
        counts = dict(db.execute("SELECT outcome, COUNT(*) FROM visits GROUP BY outcome"))
        ornaments = db.execute(
            "SELECT ornament FROM visits WHERE ornament IS NOT NULL ORDER BY rowid"
        )
        return {
            "wins": counts.get("turned_away", 0),
            "losses": counts.get("came_in", 0),
            "ornaments": [self.ornaments[ornament] for ornament, in ornaments],
        }

    def read_horse(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN")
            return self.horse(db)

    def create(self):
        with self.write() as db:
            start = db.execute("SELECT COUNT(*) FROM visits").fetchone()[0]
            current, events = match.new(uuid4().hex, "The house", self.verse(start),
                                        self.lexicon, time.time())
            record = {"start": start, "events": [], "hints": [], "farewell": None}
            self.record_events(record, events)
            db.execute("INSERT INTO visits (id, record) VALUES (?, ?)", (current.id, "{}"))
            self.save(db, current, record)
            return self.view(db, current, record, events)

    def read_or_act(self, visit_id, action=None, body=b""):
        with self.write() as db:
            row = db.execute("SELECT record FROM visits WHERE id = ?", (visit_id,)).fetchone()
            if row is None:
                raise ApiError(404, "visit_not_found", "Start a new visit from the door.")
            record = json.loads(row[0])
            current = match.Match(**record["match"])
            current = replace(current, verse=match.Verse(**current.verse),
                              answers=tuple(current.answers))
            now = time.time()
            events = ()
            if current.state != "over":
                current, events = match.expire(current, now)
            conflict = action is not None and current.state != "awaiting_answer"
            if action is not None and not conflict:
                current, events = self.act(db, current, record, action, body, now)
            if (action is not None and not conflict) or events:
                self.record_events(record, events)
                self.save(db, current, record)
            view = self.view(db, current, record, events)
        if conflict:
            raise ApiError(409, "wrong_state", "This visit has ended. Start another visit.")
        return view

    def act(self, db, current, record, action, body, now):
        if action == "answer":
            data = json_body(body, {"line"}, optional={"after"})
            line, after = data["line"], data.get("after")
            if after is not None and type(after) is not int:
                raise ApiError(400, "invalid_after",
                               "Send after as the number of the last event you saw.")
            if after is not None and after != len(record["events"]):
                raise ApiError(409, "stale_turn",
                               "Mari has moved on. Read the visit again, then sing back.")
            if not isinstance(line, str) or "\n" in line or "\r" in line:
                raise ApiError(400, "invalid_line", "Send your excuse as one line of text.")
            current, events = match.answer(current, line, self.lexicon, BLOCKED, now)
        else:
            json_body(body, set(), allow_empty=True)
            if action == "hint":
                words = self.bank["hints"][current.verse.target]
                words = [word for word in words
                         if self.lexicon.verdict(word, current.verse.target) == "perfect"]
                record["hints"].append({"round": current.round, "words": words, "at": now})
                return current, ()
            current, events = match.let_in(current, now)

        if current.state == "awaiting_verse":
            verse = self.verse(record["start"] + current.round)
            current, followup = match.next_verse(current, verse, self.lexicon, now)
            events += followup
        if current.state == "awaiting_ornament":
            losses = self.outcome_count(db, "came_in")
            ornament = tuple(self.ornaments)[losses % len(self.ornaments)]
            current, followup = match.pin(current, ornament, now)
            events += followup
        if current.outcome in self.bank["farewells"]:
            lines = self.bank["farewells"][current.outcome]
            record["farewell"] = lines[self.outcome_count(db, current.outcome) % len(lines)]
        return current, events

    @staticmethod
    def outcome_count(db, outcome):
        return db.execute(
            "SELECT COUNT(*) FROM visits WHERE outcome = ?", (outcome,)
        ).fetchone()[0]

    @staticmethod
    def record_events(record, events):
        for event in events:
            record["events"].append({"number": len(record["events"]) + 1, **asdict(event)})

    @staticmethod
    def save(db, current, record):
        record["match"] = asdict(current)
        db.execute(
            "UPDATE visits SET record = ?, outcome = ?, ornament = ? WHERE id = ?",
            (json.dumps(record), current.outcome, current.ornament, current.id),
        )

    def view(self, db, current, record, events):
        verse = {**asdict(current.verse), "target": current.verse.target}
        feedback = next((asdict(event) for event in events
                         if event.kind in {"answer", "stumble", "stopped"}), None)
        if feedback and feedback["kind"] == "stopped":
            feedback["reason"] = current.reason
        if feedback:
            reason = feedback["reason"]
            feedback["help"] = self.bank["help"].get(reason)
            feedback["ending"] = rhyme.last_word(feedback["text"] or "")
        return {
            **asdict(current),
            "verse": verse,
            "events": record["events"],
            "hints": record["hints"],
            "feedback": feedback,
            "farewell": record["farewell"],
            "award": self.ornaments.get(current.ornament),
            "horse": self.horse(db),
        }


def json_body(body, keys, *, optional=frozenset(), allow_empty=False):
    message = ("Send a JSON object with one line field."
               if keys else "Send an empty body or an empty JSON object.")
    if not body and allow_empty:
        return {}
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        raise ApiError(400, "invalid_json", message) from None
    if not isinstance(value, dict) or not keys <= value.keys() <= keys | optional:
        raise ApiError(400, "invalid_shape", message)
    if any(isinstance(item, str) and re.search(r"[\ud800-\udfff]", item)
           for item in value.values()):
        raise ApiError(400, "invalid_text", "Use valid Unicode text in your excuse.")
    return value


class PlayServer(ThreadingHTTPServer):
    def __init__(self, port, database):
        self.store = VisitStore(database)
        super().__init__(("127.0.0.1", port), PlayHandler)


class PlayHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def do_GET(self):
        self.dispatch()

    def do_HEAD(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def do_DELETE(self):
        self.dispatch()

    def send_error(self, code, message=None, explain=None):
        self.respond_json(code, {"error": {"code": "http_error",
                                           "message": "Open the door or use a supported API route."}})

    def dispatch(self):
        try:
            path = unquote(urlsplit(self.path).path, errors="strict")
            if path in {"/mcp", "/llms.txt"}:
                return mcp.serve(self, path, ApiError)
            if self.command == "DELETE":
                return self.send_error(501)
            if path.startswith("/api/"):
                if self.headers.get("Sec-Fetch-Site") == "cross-site":
                    raise ApiError(403, "local_only", "Open the app on this computer to play.")
                status, payload = self.api(path)
                self.respond_json(status, payload)
            else:
                self.static_file(path)
        except ApiError as error:
            self.respond_json(error.status, {"error": {"code": error.code,
                                                       "message": str(error)}})
        except (UnicodeError, ValueError):
            self.send_error(400)
        except sqlite3.Error:
            self.respond_json(503, {"error": {"code": "storage_busy",
                                               "message": "Try again in a moment."}})

    def read_body(self):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") is not None or len(lengths) > 1:
            raise ApiError(400, "invalid_length", "Send a fixed-length body of up to 4 KB.")
        length = lengths[0] if lengths else "0"
        if not re.fullmatch(r"[0-9]{1,10}", length):
            raise ApiError(400, "invalid_length", "Send a fixed-length body of up to 4 KB.")
        if int(length) > BODY_LIMIT:
            raise ApiError(400, "body_too_large", "Shorten the request body to 4 KB or less.")
        try:
            body = self.rfile.read(int(length))
        except TimeoutError:
            body = None
        if body is None or len(body) != int(length):
            raise ApiError(400, "incomplete_body", "Resend the complete request body.")
        return body

    def api(self, path):
        store = self.server.store
        method = "GET" if self.command == "HEAD" else self.command
        route = VISIT_ROUTE.fullmatch(path)
        if path == "/api/visits" and method == "POST":
            json_body(self.read_body(), set(), allow_empty=True)
            return 201, store.create()
        if path == "/api/horse" and method == "GET":
            return 200, store.read_horse()
        if route:
            visit_id, action = route.groups()
            if action is None and method == "GET":
                return 200, store.read_or_act(visit_id)
            if action is not None and method == "POST":
                return 200, store.read_or_act(visit_id, action, self.read_body())
        if route or path in {"/api/visits", "/api/horse"}:
            raise ApiError(405, "wrong_method", "Use GET to read or POST on the action route.")
        raise ApiError(404, "not_found", "Open the door or use a supported API route.")

    def static_file(self, path):
        if self.command not in {"GET", "HEAD"}:
            raise ApiError(405, "wrong_method", "Use GET to open the door.")
        relative = "index.html" if path == "/" else path.removeprefix("/static/")
        if path != "/" and not path.startswith("/static/"):
            raise ApiError(404, "not_found", "Open the app from /.")
        file = (STATIC / relative).resolve()
        if not file.is_relative_to(STATIC.resolve()) or not file.is_file():
            raise ApiError(404, "not_found", "Open the app from /.")
        content_type = mimetypes.guess_type(file)[0] or "application/octet-stream"
        self.respond(200, content_type, file.read_bytes())

    def respond_json(self, status, payload):
        self.respond(status, "application/json; charset=utf-8",
                     json.dumps(payload, ensure_ascii=True).encode("utf-8"))

    def respond(self, status, content_type, payload):
        status = HTTPStatus(status)
        self.log_request(status)
        self.send_response_only(status)
        self.send_header("Date", self.date_time_string())
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--db", type=Path, default=ROOT / "visits.sqlite3")
    args = parser.parse_args()
    with PlayServer(args.port, args.db) as server:
        print(f"Rhyme or Let Me In: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
