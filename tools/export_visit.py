"""Export named visits from a play.py database as a classic replay data script."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mari.rhyme import last_word


REDACTED = "[not shown]"


def read_records(database, visit_ids):
    records = []
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        for visit_id in dict.fromkeys(visit_ids):
            row = db.execute("SELECT record FROM visits WHERE id = ?", (visit_id,)).fetchone()
            if row is None:
                raise ValueError(f"Visit not found: {visit_id}")
            records.append(json.loads(row[0]))
    return records


def export_events(record, help_by_reason, include_answers):
    for event in record["events"]:
        event = event.copy()
        kind = event["kind"]
        text = event["text"]
        if kind in {"answer", "stumble"}:
            if include_answers:
                event["ending"] = last_word(text or "")
            else:
                event.pop("ending", None)
                if text is not None:
                    event["text"] = REDACTED
        if kind == "stopped" and not event["reason"]:
            event["reason"] = record["match"]["reason"]
        if kind in {"stumble", "stopped"}:
            event["help"] = help_by_reason.get(event["reason"])
        yield event


def export_visits(database, visit_ids, include_answers=False):
    records = read_records(database, visit_ids)
    bank = json.loads((ROOT / "data" / "bank.json").read_text(encoding="utf-8"))
    ornaments = {entry["id"]: entry for entry in bank["ornaments"]}

    # Limit the horse history to the explicitly selected records.
    horse = {"wins": 0, "losses": 0, "ornaments": []}
    views = {}
    for record in sorted(records, key=lambda entry: entry["match"]["last_at"]):
        visit = record["match"]
        verse = visit["verse"]
        outcome = visit["outcome"]
        award = ornaments.get(visit["ornament"])
        horse["wins"] += outcome == "turned_away"
        horse["losses"] += outcome == "came_in"
        if award:
            horse["ornaments"].append(award)

        views[visit["id"]] = {
            **visit,
            "verse": {**verse, "target": last_word(verse["line2"])},
            "answers": visit["answers"] if include_answers else [REDACTED] * len(visit["answers"]),
            "events": list(export_events(record, bank["help"], include_answers)),
            "hints": record["hints"],
            "feedback": None,
            "farewell": record["farewell"],
            "award": award,
            "horse": {**horse, "ornaments": horse["ornaments"].copy()},
        }
    return [views[record["match"]["id"]] for record in records]


def replay_script(visits):
    # Escape markup delimiters even when the script is embedded in an HTML document.
    payload = json.dumps(visits, ensure_ascii=True, indent=2)
    payload = payload.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    return f"window.VISITS = {payload};\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("visit_ids", metavar="VISIT_ID", nargs="+")
    parser.add_argument("--db", type=Path, default=ROOT / "visits.sqlite3")
    parser.add_argument("--output", type=Path, default=ROOT / "static" / "replay_data.js")
    parser.add_argument("--include-answers", action="store_true")
    args = parser.parse_args()

    try:
        visits = export_visits(args.db, args.visit_ids, args.include_answers)
        args.output.write_text(replay_script(visits), encoding="utf-8")
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
