"""Run deployment checks locally against loopback servers and fake Sprite tools."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
from threading import Thread
import time
import unittest

from play import PlayHandler, PlayServer


ROOT = Path(__file__).resolve().parents[1]
MEASURE = ROOT / "deploy" / "measure.py"
INSTALL = ROOT / "deploy" / "install.sh"


class LocalPlayServer(PlayServer):
    # Queue the whole burst even when the local test runner is busy.
    request_queue_size = 64


class QuietPlayHandler(PlayHandler):
    def log_message(self, format, *args):
        pass


class ErrorHandler(BaseHTTPRequestHandler):
    requests = 0

    def do_GET(self):
        type(self).requests += 1
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        # This would pass body validation if the status were ignored.
        self.wfile.write(b'{"wins":0,"losses":0,"ornaments":[]}')

    do_POST = do_GET

    def log_message(self, format, *args):
        pass


class BurstServer(ThreadingHTTPServer):
    request_queue_size = 64


@contextmanager
def serve(server):
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


class MeasureTests(unittest.TestCase):
    def run_measure(self, port, *args):
        return subprocess.run(
            [sys.executable, str(MEASURE), f"http://127.0.0.1:{port}", "--idle-wait", "0", *args],
            capture_output=True, text=True, timeout=45,
        )

    def test_shape_and_ornament_survives_reopening_play_server(self):
        with tempfile.TemporaryDirectory() as directory, ThreadPoolExecutor(1) as runner:
            root = Path(directory)
            database = root / "game.sqlite3"
            requested, completed = root / "requested", root / "completed"
            hook = textwrap.dedent("""
                from pathlib import Path
                import sys
                import time

                Path(sys.argv[1]).touch()
                deadline = time.monotonic() + 20
                while not Path(sys.argv[2]).exists():
                    if time.monotonic() > deadline:
                        sys.exit(1)
                    time.sleep(0.02)
            """)
            first = LocalPlayServer(0, database)
            first.RequestHandlerClass = QuietPlayHandler
            port = first.server_port
            with serve(first):
                measurement = runner.submit(
                    self.run_measure, port, "--restart-command",
                    sys.executable, "-c", hook, str(requested), str(completed),
                )
                deadline = time.monotonic() + 20
                while not requested.exists() and not measurement.done() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(requested.exists(), "Measurement did not reach the restart check")
            reopened = LocalPlayServer(port, database)
            reopened.RequestHandlerClass = QuietPlayHandler
            with serve(reopened):
                completed.touch()
                result = measurement.result(timeout=25)

        report = json.loads(result.stdout)
        self.assertEqual(set(report), {"schema_version", "ok", "requests", "first_after_idle",
                                      "warm", "peer_headers", "sqlite_persistence", "concurrency"})
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["first_after_idle"]["http_status"], 200)
        self.assertIsInstance(report["first_after_idle"]["seconds"], float)
        self.assertIsInstance(report["warm"]["median_seconds"], float)
        self.assertIsInstance(report["warm"]["p95_seconds"], float)
        self.assertEqual(report["warm"]["successes"], 30)
        self.assertEqual(report["concurrency"]["clients"], 20)
        self.assertEqual(report["concurrency"]["successes"], 20)
        self.assertEqual(report["requests"], 56)
        self.assertEqual(report["sqlite_persistence"],
                         {"status": "checked", "survived": True, "error": None, "requests": 3})
        self.assertEqual(report["peer_headers"],
                         {"status": "unavailable", "names": None, "error": "http_404"})
        self.assertFalse(report["ok"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("| Concurrent errors (20) | 0/20 |", result.stderr)

    def test_stopped_server_has_zero_successes(self):
        with tempfile.TemporaryDirectory() as directory:
            game = LocalPlayServer(0, Path(directory) / "game.sqlite3")
            port = game.server_port
            game.server_close()
            result = self.run_measure(port)
        self.assert_failure_report(result, "transport")

    def test_http_500_has_zero_successes(self):
        ErrorHandler.requests = 0
        with serve(BurstServer(("127.0.0.1", 0), ErrorHandler)) as server:
            result = self.run_measure(server.server_port)
        report = self.assert_failure_report(result, "http_500")
        self.assertEqual(report["first_after_idle"]["http_status"], 500)
        self.assertEqual(report["requests"], ErrorHandler.requests)

    def assert_failure_report(self, result, error):
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertFalse(report["ok"])
        self.assertIsNone(report["first_after_idle"]["seconds"])
        self.assertEqual(report["first_after_idle"]["error"], error)
        self.assertIsNone(report["warm"]["median_seconds"])
        self.assertIsNone(report["warm"]["p95_seconds"])
        self.assertEqual(report["warm"]["successes"], 0)
        self.assertEqual(report["warm"]["errors_by_kind"], {error: 30})
        self.assertEqual(report["concurrency"]["successes"], 0)
        self.assertEqual(report["concurrency"]["errors_by_kind"], {error: 20})
        self.assertEqual(report["requests"], 53)
        return report

    def test_dry_run_sends_no_requests_or_restart_command(self):
        ErrorHandler.requests = 0
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "restart-was-called"
            with serve(BurstServer(("127.0.0.1", 0), ErrorHandler)) as server:
                result = self.run_measure(
                    server.server_port, "--dry-run", "--restart-command",
                    sys.executable, "-c",
                    "import pathlib, sys; pathlib.Path(sys.argv[1]).touch()", str(marker),
                )
            self.assertFalse(marker.exists())
        self.assertEqual(result.returncode, 0)
        self.assertEqual(ErrorHandler.requests, 0)
        self.assertIn("Up to 63 app HTTP attempts", result.stdout)
        self.assertIn("zero requests", result.stdout)


class InstallTests(unittest.TestCase):
    def test_shell_syntax(self):
        subprocess.run(["sh", "-n", str(INSTALL)], check=True, timeout=5)

    def test_install_twice_keeps_state_and_reuses_same_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = root / "staged release"
            (release / "deploy").mkdir(parents=True)
            installer = release / "deploy" / "install.sh"
            installer.write_bytes(INSTALL.read_bytes())
            for relative in ("play.py", "mari/__init__.py", "static/index.html",
                             "data/bank.json", "data/cmudict.dict"):
                target = release / relative
                target.parent.mkdir(exist_ok=True)
                target.touch()
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.add_fake(bin_dir / "python3", """                printf 'fake-secret-from-python\n' >&2
                if [ "$1" = "-B" ] && [ "${3:-}" = "--help" ]; then
                    printf 'usage: play.py [--host HOST]\n'
                fi
            """)
            self.add_fake(bin_dir / "sprite-env", """                printf 'fake-secret-from-tool\n'
                printf 'fake-secret-from-tool\n' >&2
                test "$1 $2 $3" = 'service register http' || exit 2
                printf '%s\n' "$@" > "$HOME/http.service"
                printf 'register\n' >> "$HOME/calls"
            """)
            home = root / "home"
            home.mkdir()
            env = dict(os.environ, HOME=str(home), PATH=f"{bin_dir}:{os.environ['PATH']}")
            state = home / "rhyme" / "state" / "visits.sqlite3"
            for index in range(2):
                result = subprocess.run(["sh", str(installer)], env=env, cwd=root,
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((result.stdout, result.stderr), ("", ""))
                manifest = (home / "http.service").read_text().splitlines()
                self.assertEqual(manifest, ["service", "register", "http", "--port", "8080",
                                           "--protocol", "http", "--restart", "always", "--",
                                           "python3", "-B", str(release.resolve() / "play.py"), "--host",
                                           "0.0.0.0", "--port", "8080", "--db", str(state)])
                self.assertTrue(state.parent.is_dir())
                if index == 0:
                    state.write_bytes(b"existing database")
                self.assertEqual(state.read_bytes(), b"existing database")
            self.assertEqual((home / "calls").read_text().splitlines(), ["register", "register"])

    @staticmethod
    def add_fake(path, body):
        path.write_text("#!/bin/sh\n" + textwrap.dedent(body))
        path.chmod(0o755)


if __name__ == "__main__":
    unittest.main()
