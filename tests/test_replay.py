"""Check the replay's export format and offline boundary."""

from html.parser import HTMLParser
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from play import ROOT, VisitStore


EXPORTER = ROOT / "tools" / "export_visit.py"
SCRIPT_PREFIX = "window.VISITS = "
MARKUP_REPLY = "I set </script><script>window.replayInjected=1</script> adrift by the shore."


def read_script(script):
    return json.loads(script.removeprefix(SCRIPT_PREFIX).removesuffix(";\n"))


class ScriptParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.inside_script = False

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.scripts.append("")
            self.inside_script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.inside_script = False

    def handle_data(self, data):
        if self.inside_script:
            self.scripts[-1] += data


class ReplayExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.database = Path(directory.name) / "visits.sqlite3"
        store = VisitStore(cls.database, keep_words=True)
        selected = store.create()
        cls.selected_id = selected["id"]

        def submit(line):
            body = json.dumps({"line": line}).encode()
            return store.read_or_act(cls.selected_id, "answer", body)

        stumble = submit("The wallpaper escaped down the stairs.")
        assert stumble["feedback"]["kind"] == "stumble"
        accepted = submit(MARKUP_REPLY)
        assert accepted["feedback"]["kind"] == "answer"
        cls.selected_view = store.read_or_act(cls.selected_id, "let-in")

        other = store.create()
        cls.other_id = other["id"]
        cls.other_award = store.read_or_act(cls.other_id, "let-in")["award"]

    def run_export(self, *args):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "replay_data.js"
            result = subprocess.run(
                [sys.executable, str(EXPORTER), "--db", str(self.database),
                 "--output", str(output), *args],
                capture_output=True, text=True, check=False,
            )
            script = output.read_text(encoding="utf-8") if output.exists() else None
            return result, script

    def exported(self, *args):
        result, script = self.run_export(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(script.startswith(SCRIPT_PREFIX))
        self.assertTrue(script.endswith(";\n"))
        return script

    def test_export_has_visit_shape_and_only_named_records(self):
        script = self.exported(self.selected_id)
        visits = read_script(script)
        self.assertEqual([visit["id"] for visit in visits], [self.selected_id])
        visit = visits[0]
        self.assertEqual(visit.keys(), self.selected_view.keys() - {"writing_next_verse"})
        self.assertEqual(visit["verse"], self.selected_view["verse"])
        self.assertEqual(visit["hints"], self.selected_view["hints"])
        self.assertEqual(visit["farewell"], self.selected_view["farewell"])
        self.assertEqual(visit["outcome"], "came_in")
        self.assertEqual(visit["horse"]["ornaments"], [self.selected_view["award"]])
        self.assertNotIn(self.other_id, script)
        self.assertNotIn(self.other_award["id"], script)

    def test_ids_are_required_and_unknown_ids_fail_before_writing(self):
        for ids in ((), (self.selected_id, "unknown")):
            with self.subTest(ids=ids):
                result, script = self.run_export(*ids)
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(script)

    def test_answers_and_failed_replies_are_redacted_by_default(self):
        script = self.exported(self.selected_id)
        visit, = read_script(script)
        self.assertEqual(visit["answers"], ["[not shown]"])
        submissions = [event for event in visit["events"] if event["kind"] in ("answer", "stumble")]
        self.assertEqual([event["text"] for event in submissions], ["[not shown]", "[not shown]"])
        self.assertEqual([event["reason"] for event in submissions], ["no_rhyme", "perfect"])
        for private_text in ("shore", "wallpaper", "stairs", "replayInjected"):
            self.assertNotIn(private_text, script)

    def test_included_script_closer_is_safe_and_round_trips(self):
        script = self.exported("--include-answers", self.selected_id)
        self.assertNotIn("</script", script.lower())
        parser = ScriptParser()
        parser.feed(f"<script>{script}</script>")
        self.assertEqual(parser.scripts, [script])
        visit, = read_script(parser.scripts[0])
        self.assertEqual(visit["answers"], [MARKUP_REPLY])
        answer, = [event for event in visit["events"] if event["kind"] == "answer"]
        self.assertEqual(answer["text"], MARKUP_REPLY)
        self.assertEqual(answer["ending"], "shore")

    def test_replay_uses_local_classic_scripts_and_no_api_calls(self):
        script = (ROOT / "static" / "replay.js").read_text(encoding="utf-8")
        self.assertNotIn("/api/", script)
        self.assertNotIn("fetch", script)
        html = (ROOT / "static" / "replay.html").read_text(encoding="utf-8")
        self.assertNotIn('type="module"', html)
        self.assertIn('src="replay_data.js"', html)
        self.assertIn('src="replay.js"', html)

    def test_live_game_link_uses_the_replay_origin_except_for_local_files(self):
        html = (ROOT / "static" / "replay.html").read_text(encoding="utf-8")
        script = (ROOT / "static" / "replay.js").read_text(encoding="utf-8")
        self.assertIn('id="live-link" href="/" data-live-url=', html)
        self.assertIn('if (window.location.protocol === "file:") liveLink.href = liveLink.dataset.liveUrl;',
                      script)

    def test_replay_handles_an_erased_song(self):
        script = (ROOT / "static" / "replay.js").read_text(encoding="utf-8")
        self.assertIn('event.text?.split("\\n") ?? ["Song erased."]', script)


if __name__ == "__main__":
    unittest.main()
