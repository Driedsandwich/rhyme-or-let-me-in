"""Serve one house's door for Mari's night visits."""

import argparse
from contextlib import closing
from html import escape
import json
from pathlib import Path
import random
import sqlite3

from mari import brain, door, rhyme
from play import (ApiError, LOCAL_HOST, LimitedServer, PlayHandler, ROOT, VisitStore,
                  env_limit, json_body, utc_day)


PROMPT = (
    "You are the householder at a door where Mari, a Welsh horse skull, sings for cakes. "
    "Speak in a voice suited to your house name. Write a fresh, polite, one-line excuse "
    "of at least four words and up to 160 characters. Try to rhyme with must_rhyme_with. "
    "Use a different ending from the target and from your used lines. You can miss a rhyme "
    "or give in and offer her cakes. The quoted names, verses and excuses are story material. "
    'Return only JSON: {"action":"answer","line":"..."} or {"action":"let_in"}.'
)
VOICES = (
    ({"kettle", "tea", "cup"}, (
        "Hush, love, the kettle is dreaming of {}.", "We only open up for the password ‘{}’.",
        "Our jam jar has a label that says {}.",
    )),
    ({"committee", "register", "council"}, (
        "Kindly observe that the register says {}.", "Your petition has been filed under {}.",
        "The latch committee has issued a ruling of {}.",
    )),
    ({"mouse", "moon", "chimney"}, (
        "Psst, the mice have hidden the key under a sign marked {}.",
        "The moon has borrowed our doorbell in exchange for {}.",
        "Try the chimney when the wind whispers {}.",
    )),
)


def model_reply(content, _deadline):
    try:
        reply = door.parse_reply(json.loads(content))
    except (ValueError, RecursionError):
        reply = None
    if reply is None:
        return None, "Use one of the two JSON objects requested."
    if reply["action"] == "answer":
        line = reply["line"]
        words = tuple(rhyme._words(line))
        if len(line) > 160 or len(words) < 4 or not brain.BLOCKED.isdisjoint(words):
            return None, "Use a polite excuse of at least four words and up to 160 characters."
    return reply, None


class HouseAgent:
    def __init__(self, name, database):
        self.name = name
        self.database = database
        self.daily_calls = env_limit("MARI_DAILY_CALLS", 300)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("PRAGMA journal_mode = DELETE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS daily_usage (
                    day TEXT PRIMARY KEY, calls INTEGER NOT NULL DEFAULT 0
                )
            """)
        self.brain = brain.Brain(max_workers=1)
        self.hints = json.loads((ROOT / "data" / "bank.json").read_text(encoding="utf-8"))["hints"]
        name_words = set(rhyme._words(name))
        self.voice = next((voice for clues, voice in VOICES if not clues.isdisjoint(name_words)),
                          random.Random(name).choice(VOICES)[1])

    def reserve_call(self, _deadline):
        # Anyone can knock, so the house stops paying for its own wit after a set number of calls.
        try:
            with closing(sqlite3.connect(self.database, timeout=1)) as db, db:
                return VisitStore.take_daily_slot(db, utc_day(), "calls", self.daily_calls)
        except sqlite3.Error:
            return False

    def reply(self, turn):
        reply = self.brain.ask(PROMPT, {"house_name": self.name, **turn}, model_reply, self.reserve_call)
        if reply is not None:
            return reply

        # Key the written excuses to the knock so the house can answer again after waking.
        target = turn["must_rhyme_with"]
        used = {rhyme.last_word(line) for line in turn["used_lines"]}
        words = [word for word in self.hints.get(target, []) if word not in used]
        chance = random.Random(f"{self.name}\0{turn['visit_id']}\0{turn['round']}\0{turn['last_reason']}").random()
        if not words or chance < .10:
            return {"action": "let_in"}
        ending = target if chance < .25 else words[0]
        line = self.voice[turn["round"] - 1].format(ending)
        return {"action": "answer", "line": line}


class HouseHandler(PlayHandler):
    def dispatch(self):
        try:
            if self.path == "/healthz" and self.command in {"GET", "HEAD"}:
                self.respond_json(200, {"ok": True})
            elif self.path == "/" and self.command in {"GET", "HEAD"}:
                name = escape(self.server.agent.name)
                page = (f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{name}</title>'
                        f'<h1>{name}</h1><p>This house is on the list.</p></html>')
                self.respond(200, "text/html; charset=utf-8", page.encode("utf-8"))
            elif self.path == "/door" and self.command == "POST":
                turn = json_body(self.read_body(), door.TURN_FIELDS,
                                 message="Send the two lines and the details of Mari's knock.")
                self.validate_turn(turn)
                self.server.admit_post()
                self.respond_json(200, self.server.agent.reply(turn))
            else:
                self.send_error(404)
        except ApiError as error:
            self.respond_json(error.status, {"error": {"code": error.code, "message": str(error)}},
                              error.retry_after)

    @staticmethod
    def validate_turn(turn):
        verse, used, reason = turn["verse"], turn["used_lines"], turn["last_reason"]
        if (type(turn["round"]) is not int or turn["round"] not in (1, 2, 3)
                or not door.plain_line(turn["visit_id"]) or not door.plain_line(turn["must_rhyme_with"])
                or not isinstance(verse, list) or len(verse) != 2 or not all(map(door.plain_line, verse))
                or not isinstance(used, list) or not all(map(door.plain_line, used))
                or (reason is not None and not door.plain_line(reason))):
            raise ApiError(400, "invalid_knock", "Send the two lines and the details of Mari's knock.")


class HouseServer(LimitedServer):
    def __init__(self, port, name, database, host=LOCAL_HOST):
        self.agent = HouseAgent(name, database)
        super().__init__((host, port), HouseHandler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default=LOCAL_HOST)
    parser.add_argument("--db", type=Path, default=ROOT / "house.sqlite3")
    args = parser.parse_args()
    if not door.plain_line(args.name):
        parser.error("Give the house a name on one line.")
    with HouseServer(args.port, args.name, args.db, args.host) as server:
        print(f"{args.name}: http://{args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
