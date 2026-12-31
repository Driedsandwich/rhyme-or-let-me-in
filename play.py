"""Serve Rhyme or Let Me In."""

import argparse
from collections import deque
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BufferedReader, RawIOBase
import json
import logging
import math
import mimetypes
import os
from pathlib import Path
import re
import sqlite3
from threading import BoundedSemaphore, Event, Lock, Thread
import time
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from mari import brain, door, match, mcp, rhyme


ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
ROSTER = ROOT / "data" / "houses.json"
BODY_LIMIT = 4096
REQUEST_TIMEOUT = 10
LOCAL_HOST = "127.0.0.1"
PEER_HEADERS = ("CF-Connecting-IP", "Client-IP", "Fly-Client-IP", "Forwarded",
                "True-Client-IP", "X-Client-IP", "X-Forwarded-For", "X-Real-IP")
VISIT_ROUTE = re.compile(r"/api/visits/([^/]+)(?:/(answer|let-in|hint))?")
HOUSE_VISIT_ROUTE = re.compile(r"/api/house-visits/([0-9]+)")
HOUSE_VISITS = "/api/house-visits"
HOUSE_VISIT_TIMEOUT = 600
SWEEP_INTERVAL = 60
VISIT_POST_LIMIT = 20
SUBMISSIONS = {"answer", "stumble", "stopped"}
ENV_CEILING = 1_000_000
ENV_LIMITS = {
    "MARI_MAX_CONNECTIONS": (32, 1),
    "MARI_POSTS_PER_MINUTE": (240, 0),
    "MARI_DAILY_VISITS": (3000, 0),
    "MARI_DAILY_CALLS": (300, 0),
    "MARI_HOUSE_COOLDOWN_SECONDS": (600, 0),
    "MARI_DAILY_HOUSE_VISITS": (40, 0),
}


class ApiError(Exception):
    def __init__(self, status, code, message, retry_after=None, *, visit_id=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_after = retry_after
        self.visit_id = visit_id


def env_limit(name, default, minimum=0):
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        raise ValueError(f"{name} must be an integer.") from None
    if not minimum <= value <= ENV_CEILING:
        raise ValueError(f"{name} must be from {minimum} to {ENV_CEILING}.")
    return value


def utc_day():
    return datetime.now(UTC).date().isoformat()


def stale_turn():
    return ApiError(409, "stale_turn", "Mari has moved on. Read the visit again, then sing back.")


class VisitStore:
    def __init__(self, database, *, keep_words=False, max_workers=32):
        self.database = database
        self.keep_words = keep_words
        self.daily_visits = env_limit("MARI_DAILY_VISITS", *ENV_LIMITS["MARI_DAILY_VISITS"])
        self.daily_calls = env_limit("MARI_DAILY_CALLS", *ENV_LIMITS["MARI_DAILY_CALLS"])
        self.brain = brain.Brain(max_workers)
        self.lexicon = rhyme.load(ROOT / "data" / "cmudict.dict")
        self.bank = json.loads((ROOT / "data" / "bank.json").read_text(encoding="utf-8"))
        self.verses = tuple(match.Verse(*lines, "bank") for lines in self.bank["verses"])
        self.ornaments = {entry["id"]: entry for entry in self.bank["ornaments"]}
        self.admit_post = lambda visit_id=None: None
        self.pending_answers = set()
        self.pending_lock = Lock()
        try:
            self.initialize_db()
        except sqlite3.DatabaseError as error:
            code = getattr(error, "sqlite_errorcode", sqlite3.SQLITE_CORRUPT) & 0xff
            if code not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                raise
            self.preserve_corrupt_db()
            self.initialize_db()

    def preserve_corrupt_db(self):
        database = Path(self.database)
        backup = database.with_name(f"{database.name}.corrupt-{uuid4().hex}")
        moved = []
        try:
            for suffix in ("", "-journal", "-wal", "-shm"):
                source = Path(str(database) + suffix)
                destination = Path(str(backup) + suffix)
                try:
                    source.rename(destination)
                except FileNotFoundError:
                    if not suffix:
                        raise
                else:
                    moved.append((source, destination))
        except OSError:
            for source, destination in reversed(moved):
                destination.rename(source)
            raise
        logging.warning("Corrupt SQLite database moved from %r to %r.", str(database), str(backup))

    def initialize_db(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA journal_mode = DELETE")
            # A damaged table can sit unread until the first visit needs it.
            if db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("The database failed its integrity check.")
        with self.write() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS visits (
                    id TEXT PRIMARY KEY,
                    record TEXT NOT NULL,
                    outcome TEXT,
                    ornament TEXT,
                    ornament_at REAL
                )
            """)
            if "ornament_at" not in {column[1] for column in db.execute("PRAGMA table_info(visits)")}:
                db.execute("ALTER TABLE visits ADD COLUMN ornament_at REAL")
                rows = db.execute("SELECT id, record FROM visits WHERE ornament IS NOT NULL")
                db.executemany("UPDATE visits SET ornament_at = ? WHERE id = ?", [
                    (json.loads(record)["match"]["last_at"], visit_id) for visit_id, record in rows
                ])
            db.execute("CREATE INDEX IF NOT EXISTS visits_outcome ON visits(outcome)")
            db.execute("""
                CREATE INDEX IF NOT EXISTS visits_ornament_at ON visits(ornament_at)
                WHERE ornament IS NOT NULL
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS daily_usage (
                    day TEXT PRIMARY KEY,
                    visits INTEGER NOT NULL DEFAULT 0,
                    calls INTEGER NOT NULL DEFAULT 0
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS brain_stats (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    lines_written INTEGER NOT NULL DEFAULT 0,
                    last_ok_at TEXT
                )
            """)
            db.execute("INSERT OR IGNORE INTO brain_stats (id) VALUES (1)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS house_visits (
                    id INTEGER PRIMARY KEY,
                    house_id TEXT NOT NULL,
                    house_name TEXT NOT NULL,
                    day TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    finished_at REAL,
                    outcome TEXT,
                    ornament TEXT,
                    record TEXT NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS house_visits_day ON house_visits(day)")
            db.execute("""
                CREATE INDEX IF NOT EXISTS house_visits_house ON house_visits(house_id, started_at)
            """)
            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS house_visits_active ON house_visits((1))
                WHERE outcome IS NULL
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS house_visits_ornament_at ON house_visits(finished_at)
                WHERE ornament IS NOT NULL
            """)
            if not self.keep_words:
                self.erase_ended_words(db)
            self.expire_abandoned(db, time.time())

    @contextmanager
    def write(self, timeout=5):
        with closing(sqlite3.connect(self.database, timeout=timeout)) as db, db:
            db.execute("PRAGMA secure_delete = ON")
            db.execute("BEGIN IMMEDIATE")
            yield db

    @contextmanager
    def read(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN")
            yield db

    def check(self):
        with self.read() as db:
            db.execute("SELECT visits FROM daily_usage LIMIT 1").fetchone()
            db.execute("SELECT id FROM visits LIMIT 1").fetchone()

    @staticmethod
    def take_daily_slot(db, day, column, limit):
        if limit == 0:
            return False
        # The column is selected by the two application callers, never by the request.
        result = db.execute(f"""
            INSERT INTO daily_usage (day, {column}) VALUES (?, 1)
            ON CONFLICT (day) DO UPDATE SET {column} = {column} + 1
            WHERE {column} < ?
        """, (day, limit))
        return result.rowcount == 1

    def reserve_call(self, deadline):
        # This transaction finishes before any HTTP I/O. A busy budget falls back to the bank.
        try:
            timeout = max(0, deadline - time.monotonic())
            with self.write(timeout=timeout) as db:
                if time.monotonic() >= deadline:
                    return False
                return self.take_daily_slot(db, utc_day(), "calls", self.daily_calls)
        except sqlite3.Error:
            return False

    def recent_ornaments(self, db, limit):
        rows = db.execute("""
            SELECT ornament FROM (
                SELECT ornament, ornament_at AS pinned_at, rowid AS visit_number, 0 AS night
                FROM visits WHERE ornament IS NOT NULL
                UNION ALL
                SELECT ornament, finished_at, id, 1 FROM house_visits WHERE ornament IS NOT NULL
            ) ORDER BY pinned_at DESC, night DESC, visit_number DESC LIMIT ?
        """, (limit,)).fetchall()
        return [self.ornaments[ornament] for ornament, in reversed(rows)]

    def horse(self, db):
        counts = dict(db.execute("SELECT outcome, COUNT(*) FROM visits GROUP BY outcome"))
        written, last_ok = db.execute(
            "SELECT lines_written, last_ok_at FROM brain_stats WHERE id = 1"
        ).fetchone()
        calls = db.execute("SELECT calls FROM daily_usage WHERE day = ?", (utc_day(),)).fetchone()
        ornament_count = db.execute("""
            SELECT (SELECT COUNT(*) FROM visits WHERE ornament IS NOT NULL) +
                   (SELECT COUNT(*) FROM house_visits WHERE ornament IS NOT NULL)
        """).fetchone()[0]
        horse = {
            "wins": counts.get("turned_away", 0),
            "losses": counts.get("came_in", 0),
            "ornaments": self.recent_ornaments(db, 48),
            "ornament_count": ornament_count,
            "brain": {
                "configured": self.brain.configured,
                "model": self.brain.model,
                "lines_written": written,
                "last_ok_at": last_ok,
                "calls_today": calls[0] if calls else 0,
            },
        }
        if self.keep_words:
            horse["keep_words"] = True
        return horse

    def read_horse(self):
        with self.read() as db:
            return self.horse(db)

    def create(self):
        with self.write() as db:
            now = datetime.now(UTC)
            if self.take_daily_slot(db, now.date().isoformat(), "visits", self.daily_visits):
                self.admit_post()
                self.expire_abandoned(db, now.timestamp())
                start = db.execute("SELECT COUNT(*) FROM visits").fetchone()[0]
                verse = self.verses[start % len(self.verses)]
                current, events = match.new(uuid4().hex, "The house", verse, self.lexicon,
                                            now.timestamp())
                record = {"start": start, "events": [], "hints": [], "farewell": None}
                self.record_events(record, events, verse_source=verse.source)
                db.execute("INSERT INTO visits (id, record) VALUES (?, ?)", (current.id, "{}"))
                self.save(db, current, record)
                return self.view(db, current, record, events)
        retry_after = math.ceil((datetime.combine(now.date() + timedelta(days=1),
                                                  datetime.min.time(), UTC) - now).total_seconds())
        raise ApiError(429, "daily_visits", "The door is closed for today.", retry_after)

    @staticmethod
    def unpack(record):
        current = match.Match(**record["match"])
        return replace(current, verse=match.Verse(**current.verse), answers=tuple(current.answers))

    def load(self, db, visit_id):
        row = db.execute("SELECT record FROM visits WHERE id = ?", (visit_id,)).fetchone()
        if row is None:
            raise ApiError(404, "visit_not_found", "Start a new visit from the door.")
        record = json.loads(row[0])
        return self.unpack(record), record

    def expire_abandoned(self, db, now):
        with self.pending_lock:
            pending = self.pending_answers.copy()
        rows = db.execute("SELECT record FROM visits WHERE outcome IS NULL").fetchall()
        for (encoded,) in rows:
            record = json.loads(encoded)
            if record["match"]["id"] not in pending and now - record["match"]["last_at"] > 600:
                current, events = match.expire(self.unpack(record), now)
                self.record_events(record, events)
                self.save(db, current, record)

    def without_words(self, record):
        clean = {**record, "match": {**record["match"], "answers": [None] * len(record["match"]["answers"])}}
        clean.pop("feedback", None)
        verse = clean["match"]["verse"]
        if verse["source"] == "model":
            clean["match"]["verse"] = {**verse, "line1": "", "line2": ""}
        clean["events"] = []
        for event in record["events"]:
            if event["kind"] in SUBMISSIONS:
                event = {**event, "text": None}
                event.pop("ending", None)
            elif event["kind"] == "verse" and self.is_model_verse(record["match"], event):
                event = {**event, "text": None}
            clean["events"].append(event)
        return clean

    def is_model_verse(self, current, event):
        if "source" in event:
            return event["source"] == "model"
        if event["round"] == current["round"]:
            return current["verse"]["source"] == "model"
        # Older events lack a source. Only songbook text can be retained.
        return not any(event["text"] == "\n".join(lines) for lines in self.bank["verses"])

    def erase_ended_words(self, db):
        rows = db.execute("SELECT id, record FROM visits WHERE outcome IS NOT NULL").fetchall()
        for visit_id, encoded in rows:
            record = json.loads(encoded)
            clean = self.without_words(record)
            if clean != record:
                db.execute("UPDATE visits SET record = ? WHERE id = ?", (json.dumps(clean), visit_id))

    def next_bank_verse(self, current, record):
        previous = [event["text"].split("\n") for event in record["events"]
                    if event["kind"] == "verse" and event["text"]]
        targets = {rhyme.last_word(lines[-1]) for lines in previous}
        lines = {brain.line_key(line) for verse in previous for line in verse}
        start = record["start"] + current.round
        for index in range(start, start + len(self.verses)):
            verse = self.verses[index % len(self.verses)]
            if verse.target not in targets and lines.isdisjoint(map(brain.line_key, (verse.line1, verse.line2))):
                return verse, lines
        raise RuntimeError("The songbook has no fresh couplet.")

    def write_verse(self, answered, record):
        """Write the verse that follows an accepted answer. Hold no database lock here."""
        fallback, previous_lines = self.next_bank_verse(answered, record)
        if not self.brain.configured:
            return fallback
        with self.read() as db:
            ornaments = [ornament["name"] for ornament in self.recent_ornaments(db, 4)]
        return self.brain.write_verse(
            fallback.target, answered.round + 1, answered.answers[-1], ornaments,
            previous_lines, self.lexicon, self.reserve_call,
        ) or fallback

    @staticmethod
    def count_model_verse(db):
        db.execute("""
            UPDATE brain_stats SET lines_written = lines_written + 1, last_ok_at = ?
            WHERE id = 1
        """, (datetime.now(UTC).isoformat(),))

    def read_or_act(self, visit_id, action=None, body=b""):
        pending = False
        try:
            with self.write() as db:
                current, record = self.load(db, visit_id)
                with self.pending_lock:
                    answering = visit_id in self.pending_answers
                if answering:
                    if action is not None:
                        raise ApiError(409, "stale_turn", "Mari is still writing the next song.")
                    return self.view(db, current, record, (), writing_next_verse=True)
                if action is not None and action != "answer":
                    data = self.action_body(action, body, record)
                now = time.time()
                events = ()
                if current.state != "over":
                    current, events = match.expire(current, now)
                if action is not None and current.state == "awaiting_answer":
                    if action == "answer":
                        data = self.action_body(action, body, record)
                    if action == "hint" and any(hint["round"] == current.round for hint in record["hints"]):
                        return self.view(db, current, record, ())
                    self.admit_post(visit_id)
                    current, events = self.act(current, record, action, data, now)
                    if current.state == "awaiting_verse" and self.brain.configured:
                        after = len(record["events"])
                        with self.pending_lock:
                            pending = True
                            self.pending_answers.add(visit_id)
                    else:
                        return self.finish_action(db, current, record, events, now)
                elif events:
                    self.record_events(record, events)
                    self.save(db, current, record)
                if action is None:
                    return self.view(db, current, record, events)
            if not pending:
                raise ApiError(409, "wrong_state", "This visit has ended. Start another visit.")
            verse = self.write_verse(current, record)
            with self.write() as db:
                latest, latest_record = self.load(db, visit_id)
                if latest.state != "awaiting_answer" or len(latest_record["events"]) != after:
                    raise stale_turn()
                result = self.finish_action(db, current, record, events, time.time(), verse)
                with self.pending_lock:
                    self.pending_answers.discard(visit_id)
                    pending = False
                return result
        finally:
            if pending:
                with self.pending_lock:
                    self.pending_answers.discard(visit_id)

    @staticmethod
    def action_body(action, body, record):
        singing = action == "answer"
        data = json_body(body, {"line"} if singing else set(), optional={"after"},
                         allow_empty=not singing,
                         message=None if singing else "Send an empty request or an object with after.")
        after = data.get("after")
        if after is not None and type(after) is not int:
            raise ApiError(400, "invalid_after", "Send after as the number of the last event you saw.")
        if after is not None and after != len(record["events"]):
            raise stale_turn()
        line = data.get("line")
        if singing and (not isinstance(line, str) or "\n" in line or "\r" in line):
            raise ApiError(400, "invalid_line", "Send your excuse as one line of text.")
        return data

    def act(self, current, record, action, data, now):
        if action == "answer":
            retries = sum(event["round"] == current.round and event["kind"] == "stumble"
                          and event["reason"] in {"too_long", "unknown_word"} for event in record["events"])
            return match.answer(current, data["line"], self.lexicon, brain.BLOCKED, now,
                                free_retry=retries < 5)
        if action == "hint":
            words = [word for word in self.bank["hints"][current.verse.target]
                     if self.lexicon.verdict(word, current.verse.target) == "perfect"]
            record["hints"].append({"round": current.round, "words": words, "at": now})
            return replace(current, last_at=now), ()
        return match.let_in(current, now)

    def finish_action(self, db, current, record, events, now, verse=None):
        if current.state == "awaiting_verse":
            if verse is None:
                verse, _ = self.next_bank_verse(current, record)
            current, followup = match.next_verse(current, verse, self.lexicon, now)
            events += followup
            if verse.source == "model":
                self.count_model_verse(db)
        if current.state == "awaiting_ornament":
            losses = self.outcome_count(db, "came_in")
            ornament = tuple(self.ornaments)[losses % len(self.ornaments)]
            current, followup = match.pin(current, ornament, now)
            events += followup
        if current.outcome in self.bank["farewells"]:
            lines = self.bank["farewells"][current.outcome]
            record["farewell"] = lines[self.outcome_count(db, current.outcome) % len(lines)]
        self.record_events(record, events, verse_source=current.verse.source)
        self.save(db, current, record)
        return self.view(db, current, record, events)

    @staticmethod
    def outcome_count(db, outcome):
        return db.execute(
            "SELECT COUNT(*) FROM visits WHERE outcome = ?", (outcome,)
        ).fetchone()[0]

    @staticmethod
    def record_events(record, events, *, verse_source=None):
        for event in events:
            entry = {"number": len(record["events"]) + 1, **asdict(event)}
            if event.kind == "verse" and verse_source is not None:
                entry["source"] = verse_source
            record["events"].append(entry)

    def save(self, db, current, record):
        saved = {**record, "match": asdict(current)}
        if current.state == "over" and not self.keep_words:
            saved = self.without_words(saved)
        db.execute(
            "UPDATE visits SET record = ?, outcome = ?, ornament = ?, ornament_at = ? WHERE id = ?",
            (json.dumps(saved), current.outcome, current.ornament,
             current.last_at if current.ornament else None, current.id),
        )

    def view(self, db, current, record, events, *, writing_next_verse=False):
        verse = {**asdict(current.verse), "target": current.verse.target}
        feedback = next((asdict(event) for event in events if event.kind in SUBMISSIONS), None)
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
            "writing_next_verse": writing_next_verse,
            "farewell": record["farewell"],
            "award": self.ornaments.get(current.ornament),
            "horse": self.horse(db),
        }


class HouseVisits:
    summary_fields = "id, house_id, house_name, started_at, finished_at, outcome"

    def __init__(self, store, roster_path):
        self.store = store
        self.houses = door.load_roster(roster_path)
        self.cooldown = env_limit("MARI_HOUSE_COOLDOWN_SECONDS", *ENV_LIMITS["MARI_HOUSE_COOLDOWN_SECONDS"])
        self.daily_limit = env_limit("MARI_DAILY_HOUSE_VISITS", *ENV_LIMITS["MARI_DAILY_HOUSE_VISITS"])
        self.client = door.DoorClient()
        self.worker = None
        self.start_lock = Lock()

    def recover(self):
        with self.store.write() as db:
            for visit_id, encoded in db.execute("SELECT id, record FROM house_visits WHERE outcome IS NULL"):
                self.end_unfinished(db, visit_id, json.loads(encoded), "interrupted")

    def start(self, house_id):
        house = self.houses.get(house_id) if isinstance(house_id, str) else None
        if house is None:
            raise ApiError(404, "house_not_found", "That house isn’t on Mari’s list.")
        with self.start_lock:
            if self.worker is None or not self.worker.is_alive():
                self.recover()
            return self.start_worker(house)

    def start_worker(self, house):
        with self.store.write() as db:
            now = datetime.now(UTC)
            created_at = now.timestamp()
            day = now.date().isoformat()
            if db.execute("SELECT 1 FROM house_visits WHERE outcome IS NULL").fetchone():
                raise ApiError(409, "house_visit_busy", "Mari is already at another door.")
            last = db.execute("SELECT MAX(started_at) FROM house_visits WHERE house_id = ?",
                              (house.id,)).fetchone()[0]
            if last is not None and last + self.cooldown > created_at:
                retry = math.ceil(last + self.cooldown - created_at)
                finished = db.execute("""
                    SELECT id FROM house_visits WHERE house_id = ? AND outcome IS NOT NULL
                    ORDER BY finished_at DESC, id DESC LIMIT 1
                """, (house.id,)).fetchone()
                raise ApiError(429, "house_cooldown", "Give that house a little peace.", retry,
                               visit_id=finished[0] if finished else None)
            count = db.execute("SELECT COUNT(*) FROM house_visits WHERE day = ?", (day,)).fetchone()[0]
            if count >= self.daily_limit:
                midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), UTC)
                raise ApiError(429, "daily_house_visits", "Mari’s rounds are done for today.",
                               math.ceil((midnight - now).total_seconds()))
            self.store.admit_post()
            visit_id = db.execute("""
                INSERT INTO house_visits (house_id, house_name, day, started_at, record)
                VALUES (?, ?, ?, ?, '{}')
            """, (house.id, house.name, day, created_at)).lastrowid
            record = {"start": visit_id - 1, "events": [], "reason": None}
            verse = self.store.verses[record["start"] % len(self.store.verses)]
            current, events = match.new(str(visit_id), house.name, verse, self.store.lexicon, created_at)
            self.store.record_events(record, events)
            self.save(db, visit_id, record)

        try:
            self.worker = Thread(target=self.run, args=(house, current, record), daemon=True)
            self.worker.start()
        except RuntimeError:
            with self.store.write() as db:
                self.end_unfinished(db, visit_id, record, "interrupted")
        return {"id": visit_id}

    @staticmethod
    def summary(row):
        visit_id, house_id, house_name, started_at, finished_at, outcome = row
        return {"id": visit_id, "house": {"id": house_id, "name": house_name},
                "started_at": started_at, "finished_at": finished_at, "outcome": outcome}

    def recent(self):
        with self.store.read() as db:
            rows = db.execute(f"SELECT {self.summary_fields} FROM house_visits ORDER BY id DESC LIMIT 10")
            return {"houses": [house.listing() for house in self.houses.values()],
                    "visits": [self.summary(row) for row in rows]}

    def detail(self, visit_id):
        with self.store.read() as db:
            row = db.execute(f"""
                SELECT {self.summary_fields}, record, ornament FROM house_visits WHERE id = ?
            """, (visit_id,)).fetchone()
        if row is None:
            raise ApiError(404, "house_visit_not_found", "That knock isn’t in Mari’s book.")
        record = json.loads(row[-2])
        return {**self.summary(row[:-2]), "events": record["events"], "reason": record["reason"],
                "award": self.store.ornaments.get(row[-1])}

    @staticmethod
    def save(db, visit_id, record, outcome=None, ornament=None):
        db.execute("""
            UPDATE house_visits SET record = ?, outcome = ?, ornament = ?, finished_at = ?
            WHERE id = ? AND outcome IS NULL
        """, (json.dumps(record), outcome, ornament, time.time() if outcome else None, visit_id))

    def end_unfinished(self, db, visit_id, record, outcome):
        record["reason"] = outcome
        events = record["events"]
        events.append({"number": len(events) + 1, "kind": outcome, "round": events[-1]["round"],
                       "text": None, "reason": outcome})
        self.save(db, visit_id, record, outcome)

    def run(self, house, current, record):
        try:
            self.visit(house, current, record)
        except Exception:
            logging.exception("House visit %s stopped unexpectedly", current.id)
            try:
                with self.store.write() as db:
                    unfinished = db.execute("SELECT record FROM house_visits WHERE id = ? AND outcome IS NULL",
                                            (current.id,)).fetchone()
                    if unfinished:
                        self.end_unfinished(db, current.id, json.loads(unfinished[0]), "interrupted")
            except sqlite3.Error:
                logging.exception("Could not mark house visit %s interrupted", current.id)

    def visit(self, house, current, record):
        deadline = time.monotonic() + HOUSE_VISIT_TIMEOUT
        timeout = door.FIRST_KNOCK_TIMEOUT
        last_reason = None
        while current.state != "over":
            reply = self.client.knock(house, {
                "visit_id": current.id, "round": current.round,
                "verse": [current.verse.line1, current.verse.line2],
                "must_rhyme_with": current.verse.target,
                "used_lines": current.answers, "last_reason": last_reason,
            }, min(timeout, deadline - time.monotonic()))
            timeout = door.LATER_KNOCK_TIMEOUT
            now = time.time()
            if reply is None:
                with self.store.write() as db:
                    self.end_unfinished(db, current.id, record, "no_answer")
                return
            if reply["action"] == "let_in":
                current, events = match.let_in(current, now)
                last_reason = None
            else:
                line = reply["line"]
                current, events = match.answer(current, line, self.store.lexicon, brain.BLOCKED, now)
                last_reason = events[0].reason or current.reason
                # Keep printable, bounded replies even when the referee grants a free retry.
                if last_reason == "unknown_word":
                    events = (replace(events[0], text=line),)
            self.store.record_events(record, events)
            # This thread owns the visit, so the model can write before the database is locked.
            verse = self.store.write_verse(current, record) if current.state == "awaiting_verse" else None
            with self.store.write() as db:
                if verse:
                    current, events = match.next_verse(current, verse, self.store.lexicon, time.time())
                    self.store.record_events(record, events)
                    if verse.source == "model":
                        self.store.count_model_verse(db)
                elif current.state == "awaiting_ornament":
                    count = db.execute("SELECT COUNT(*) FROM house_visits WHERE ornament IS NOT NULL").fetchone()[0]
                    ornament = tuple(self.store.ornaments)[count % len(self.store.ornaments)]
                    current, events = match.pin(current, ornament, now)
                    self.store.record_events(record, events)
                record["reason"] = current.reason
                self.save(db, current.id, record, current.outcome, current.ornament)
            if last_reason in {"too_long", "unknown_word"}:
                # Free retries keep their game meaning, with a bounded pace for an automated house.
                time.sleep(min(1, max(0, deadline - time.monotonic())))


def json_body(body, keys, *, optional=frozenset(), allow_empty=False, message=None):
    if message is None:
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


class DeadlineReader(RawIOBase):
    def __init__(self, sock, deadline):
        super().__init__()
        self.sock = sock
        self.deadline = deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Request deadline passed")
        self.sock.settimeout(remaining)
        return self.sock.recv_into(buffer)


class LimitedServer(ThreadingHTTPServer):
    """Cap open connections and POSTs so one busy visitor cannot take the Sprite down."""

    request_queue_size = 64

    def __init__(self, address, handler):
        self.public = address[0] != LOCAL_HOST
        self.post_limit = env_limit("MARI_POSTS_PER_MINUTE", *ENV_LIMITS["MARI_POSTS_PER_MINUTE"])
        self.posts = deque()
        self.visit_posts = {}
        self.posts_lock = Lock()
        self.max_connections = env_limit("MARI_MAX_CONNECTIONS", *ENV_LIMITS["MARI_MAX_CONNECTIONS"])
        self.connections = BoundedSemaphore(self.max_connections)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self.connections.acquire(blocking=False):
            payload = b'{"error":{"code":"server_busy","message":"Try again in a moment."}}'
            response = (
                "HTTP/1.0 503 Service Unavailable\r\n"
                "Retry-After: 1\r\nConnection: close\r\nCache-Control: no-store\r\n"
                "Content-Type: application/json; charset=utf-8\r\n"
                f"Content-Length: {len(payload)}\r\n\r\n"
            ).encode("ascii") + payload
            try:
                request.settimeout(0.25)
                request.sendall(response)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def handle_error(self, request, client_address):
        if not self.public:
            super().handle_error(request, client_address)

    def admit_post(self, visit_id=None):
        with self.posts_lock:
            now = time.monotonic()
            while self.posts and self.posts[0][0] <= now - 60:
                _, expired_id = self.posts.popleft()
                if expired_id is not None:
                    times = self.visit_posts[expired_id]
                    times.popleft()
                    if not times:
                        del self.visit_posts[expired_id]
            times = self.visit_posts.get(visit_id)
            if times and len(times) >= VISIT_POST_LIMIT:
                raise ApiError(429, "visit_post_limit", "Give this visit a moment.",
                               math.ceil(60 - (now - times[0])))
            if len(self.posts) >= self.post_limit:
                retry_after = math.ceil(60 - (now - self.posts[0][0])) if self.posts else 60
                raise ApiError(429, "post_limit", "Try again in a moment.", retry_after)
            self.posts.append((now, visit_id))
            if visit_id is not None:
                self.visit_posts.setdefault(visit_id, deque()).append(now)


class PlayServer(LimitedServer):
    def __init__(self, port, database, host=LOCAL_HOST, *, keep_words=False,
                 roster_path=ROSTER):
        if keep_words and host != LOCAL_HOST:
            raise ValueError("--keep-words requires --host 127.0.0.1.")
        self.public_origins = set(mcp.public_origins())
        self.store = VisitStore(database, keep_words=keep_words,
                                max_workers=env_limit("MARI_MAX_CONNECTIONS", *ENV_LIMITS["MARI_MAX_CONNECTIONS"]))
        self.house_visits = HouseVisits(self.store, roster_path)
        self.stop_sweep = Event()
        self.sweeper = None
        super().__init__((host, port), PlayHandler)
        self.store.admit_post = self.admit_post
        try:
            self.house_visits.recover()
            self.sweeper = Thread(target=self.sweep, daemon=True)
            self.sweeper.start()
        except BaseException:
            self.server_close()
            raise

    def sweep(self):
        while not self.stop_sweep.wait(SWEEP_INTERVAL):
            try:
                with self.store.write() as db:
                    self.store.expire_abandoned(db, time.time())
            except sqlite3.Error:
                logging.warning("Could not expire idle visits. Will retry.")

    def server_close(self):
        self.stop_sweep.set()
        if self.sweeper is not None and self.sweeper.is_alive():
            self.sweeper.join()
        super().server_close()


class PlayHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        if not self.server.public:
            super().log_message(format, *args)

    def setup(self):
        deadline = time.monotonic() + REQUEST_TIMEOUT
        super().setup()
        self.rfile.close()
        self.rfile = BufferedReader(DeadlineReader(self.request, deadline))

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except ConnectionError:
            self.close_connection = True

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
            if self.command == "POST" and self.server.public_origins:
                origins = self.headers.get_all("Origin", [])
                if origins and (len(origins) != 1 or origins[0] not in self.server.public_origins):
                    raise ApiError(403, "local_only", "Open the app to play.")
            if path in {"/mcp", "/llms.txt"}:
                return mcp.serve(self, path, ApiError)
            if self.command == "DELETE":
                return self.send_error(501)
            if path.startswith("/api/") or path == "/healthz":
                if (not self.server.public_origins and path.startswith("/api/")
                        and self.headers.get("Sec-Fetch-Site") == "cross-site"):
                    raise ApiError(403, "local_only", "Open the app to play.")
                status, payload = self.api(path)
                self.respond_json(status, payload)
            else:
                self.static_file(path)
        except ApiError as error:
            details = {"code": error.code, "message": str(error)}
            if error.visit_id is not None:
                details["visit_id"] = error.visit_id
            self.respond_json(error.status, {"error": details}, error.retry_after)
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
        if path == "/healthz" and method == "GET":
            store.check()
            return 200, {"ok": True}
        if path == "/api/peer-headers" and self.server.public:
            if method == "GET":
                return 200, {"names": [name for name in PEER_HEADERS if name in self.headers]}
            raise ApiError(405, "wrong_method", "Use GET to read the header names.")
        if path == "/api/horse" and method == "GET":
            return 200, store.read_horse()
        if path == HOUSE_VISITS:
            if method == "GET":
                return 200, self.server.house_visits.recent()
            if method == "POST":
                data = json_body(self.read_body(), {"house"}, message="Send the id from Mari’s house list.")
                return 202, self.server.house_visits.start(data["house"])
        house_visit = HOUSE_VISIT_ROUTE.fullmatch(path)
        if house_visit and method == "GET":
            return 200, self.server.house_visits.detail(house_visit[1])
        if route:
            visit_id, action = route.groups()
            if action is None and method == "GET":
                return 200, store.read_or_act(visit_id)
            if action is not None and method == "POST":
                return 200, store.read_or_act(visit_id, action, self.read_body())
        if route or house_visit or path in {"/api/visits", "/api/horse", "/healthz", HOUSE_VISITS}:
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
        payload = file.read_bytes()
        if path == "/" and (origins := mcp.public_origins()):
            # Link previews only accept absolute addresses.
            payload = payload.replace(b'content="/', f'content="{origins[0]}/'.encode())
        self.respond(200, content_type, payload)

    def respond_json(self, status, payload, retry_after=None):
        self.respond(status, "application/json; charset=utf-8",
                     json.dumps(payload, ensure_ascii=True).encode("utf-8"), retry_after)

    def respond(self, status, content_type, payload, retry_after=None):
        self.request.settimeout(REQUEST_TIMEOUT)
        status = HTTPStatus(status)
        self.log_request(status)
        self.send_response_only(status)
        self.send_header("Date", self.date_time_string())
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(payload)


def check_config():
    mcp.public_origins()
    for name, limits in ENV_LIMITS.items():
        env_limit(name, *limits)
    gateway = os.environ.get("MARI_GATEWAY", "").strip()
    if gateway and not brain.gateway_path(gateway):
        raise ValueError("MARI_GATEWAY needs a Sprite connector gateway base URL.")
    door.load_roster(ROSTER)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=LOCAL_HOST)
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--db", type=Path, default=ROOT / "visits.sqlite3")
    parser.add_argument("--keep-words", action="store_true",
                        help="Keep visitor lines for local replays (127.0.0.1 only).")
    parser.add_argument("--check-config", action="store_true",
                        help="Validate startup settings without opening the database or listening.")
    args = parser.parse_args()
    if args.keep_words and args.host != LOCAL_HOST:
        parser.error("--keep-words requires --host 127.0.0.1.")
    try:
        check_config()
        if args.check_config:
            return
        server = PlayServer(args.port, args.db, args.host, keep_words=args.keep_words)
    except ValueError as error:
        parser.error(str(error))
    with server:
        print(f"Rhyme or Let Me In: http://{args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
