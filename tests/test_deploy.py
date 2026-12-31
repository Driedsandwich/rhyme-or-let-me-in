"""Run deployment checks locally against loopback servers and fake Sprite tools."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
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
    @staticmethod
    def stage(release):
        for folder in ("deploy", "static", "data"):
            (release / folder).mkdir(parents=True, exist_ok=True)
        for relative in ("play.py", "static/index.html", "data/bank.json", "data/cmudict.dict",
                         "data/houses.json", "deploy/install.sh"):
            shutil.copyfile(ROOT / relative, release / relative)
        shutil.copytree(ROOT / "mari", release / "mari", ignore=shutil.ignore_patterns("__pycache__"))
        return release / "deploy/install.sh"

    def test_shell_syntax(self):
        subprocess.run(["sh", "-n", str(INSTALL)], check=True, timeout=5)

    def test_install_twice_keeps_state_and_reuses_same_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = root / "staged release"
            installer = self.stage(release)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.add_fake(bin_dir / "python3", """                printf 'fake-secret-from-python\n' >&2
                if [ "$2" = "-" ]; then
                    exec "$TEST_PYTHON" "$@"
                fi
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
            env = dict(os.environ, HOME=str(home), PATH=f"{bin_dir}:{os.environ['PATH']}",
                       TEST_PYTHON=sys.executable)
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

    def test_install_reuses_private_settings_across_releases_and_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            bin_dir = root / "bin"
            bin_dir.mkdir()
            self.add_fake(bin_dir / "sprite-env", """\
                printf '%s\\0' "$@" > "$HOME/http.args"
            """)
            home = root / "home"
            releases = [root / name for name in ("old release", "new release")]
            for release in releases:
                self.stage(release)
            base = {"HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}"}
            marker = root / "executed"
            value = f"""a "quoted" model 'name' $(touch '{marker}')\n  """
            settings = home / "rhyme" / "state" / "mari.env"

            def install(release, **overrides):
                result = subprocess.run(["sh", str(release / "deploy/install.sh")],
                                        env={**base, **overrides}, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                args = (home / "http.args").read_bytes().decode().split("\0")
                self.assertIn(str(release / "play.py"), args)
                self.assertFalse(marker.exists())
                return args

            args = install(releases[1], MARI_MODEL=value, MARI_REASONING="none",
                           MARI_API_KEY="secret")
            self.assertIn(f"MARI_MODEL={value}", args)
            self.assertTrue(settings.is_file())
            self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(settings.read_text()),
                             {"MARI_MODEL": value, "MARI_REASONING": "none"})
            args = install(releases[0], MARI_REASONING="")
            self.assertIn(f"MARI_MODEL={value}", args)
            self.assertIn("MARI_REASONING=", args)
            args = install(releases[1])
            self.assertIn(f"MARI_MODEL={value}", args)
            self.assertIn("MARI_REASONING=", args)

            manifest = (home / "http.args").read_bytes()
            saved = settings.read_bytes()

            def rejected(field, **overrides):
                before = settings.read_bytes()
                result = subprocess.run(["sh", str(releases[1] / "deploy/install.sh")],
                                        env={**base, **overrides}, capture_output=True, timeout=5)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")
                self.assertIn(os.fsencode(settings), result.stderr)
                self.assertIn(field.encode(), result.stderr)
                self.assertNotIn(b"test-secret", result.stderr)
                self.assertEqual((home / "http.args").read_bytes(), manifest)
                self.assertEqual(settings.read_bytes(), before)

            for damaged, field in (
                (b"[]", "JSON object"), (b'{"MARI_DAILY_VISITS": null}', "MARI_DAILY_VISITS"),
                (b'{"MARI_MODEL"', "line 1"), (b"\xff", "UTF-8"),
                (br'{"MARI_MODEL":"test-secret\u0000"}', "MARI_MODEL"),
                (br'{"MARI_MODEL":"test-secret\ud800"}', "MARI_MODEL"),
            ):
                with self.subTest(damaged=damaged):
                    settings.write_bytes(damaged)
                    rejected(field)
            settings.write_bytes(saved)
            for field, value in (("MARI_PUBLIC_ORIGIN", "https://example.test/test-secret"),
                                 ("MARI_DAILY_VISITS", "test-secret"), ("MARI_MAX_CONNECTIONS", "0"),
                                 ("MARI_DAILY_VISITS", str(2**63)), ("MARI_PUBLIC_ORIGIN", " , "),
                                 ("MARI_PUBLIC_ORIGIN", "https://example.test:0"),
                                 ("MARI_GATEWAY", "https://example.test/test-secret")):
                with self.subTest(field=field):
                    rejected(field, **{field: value})
                    startup = subprocess.run([sys.executable, str(releases[1] / "play.py")],
                                             env={**base, field: value}, capture_output=True, timeout=5)
                    self.assertEqual(startup.returncode, 2)
                    self.assertIn(field.encode(), startup.stderr)
                    self.assertNotIn(b"test-secret", startup.stderr)
            settings.write_text('{"MARI_DAILY_VISITS": "-1"}')
            rejected("MARI_DAILY_VISITS")

    def test_unwritable_settings_or_failed_registration_change_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            installer = self.stage(root / "release")
            home = root / "home"
            state = home / "rhyme" / "state"
            state.mkdir(parents=True)
            settings = state / "mari.env"
            settings.write_text('{"MARI_MODEL": "old"}')
            called = root / "called"
            self.add_fake(root / "sprite-env", f"""\
                : > "{called}"
                exit 1
            """)
            env = {"HOME": str(home), "PATH": f"{root}:{os.environ['PATH']}", "MARI_MODEL": "new"}
            for writable in (False, True):
                with self.subTest(writable=writable):
                    state.chmod(0o700 if writable else 0o500)
                    result = subprocess.run(["sh", str(installer)], env=env, capture_output=True, timeout=5)
                    state.chmod(0o700)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(called.exists(), writable)
                    self.assertEqual(json.loads(settings.read_text()), {"MARI_MODEL": "old"})
                    self.assertEqual(list(state.iterdir()), [settings])

    def test_measurement_database_registration_and_return_to_production(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            installer = self.stage(root / "release")
            home = root / "home"
            state = home / "rhyme" / "state"
            production = state / "visits.sqlite3"
            measurement = state / "disposable trial" / "visits.sqlite3"
            measurement.parent.mkdir(parents=True)
            production.write_bytes(b"reserved production content")
            args = root / "service-arguments"
            self.add_fake(root / "sprite-env", """\
                printf '%s\\0' "$@" > "$TEST_SERVICE_ARGS"
            """)
            env = {"HOME": str(home), "PATH": f"{root}:{os.environ['PATH']}",
                   "TEST_SERVICE_ARGS": str(args), "MARI_PUBLIC_ORIGIN": "https://mari.example"}
            for overrides, expected in (({"MARI_DB": str(measurement)}, measurement), ({}, production)):
                result = subprocess.run(["sh", str(installer)], env={**env, **overrides},
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(args.read_bytes().decode().split("\0")[-3:], ["--db", str(expected), ""])
                self.assertEqual(production.read_bytes(), b"reserved production content")
                self.assertEqual(json.loads((state / "mari.env").read_text()),
                                 {"MARI_PUBLIC_ORIGIN": "https://mari.example"})

    def test_startup_configuration_check_does_not_create_a_database(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "unused.sqlite3"
            result = subprocess.run(
                [sys.executable, str(ROOT / "play.py"), "--check-config", "--db", str(database)],
                env={"MARI_PUBLIC_ORIGIN": "https://mari.example,https://play.example"},
                capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(database.exists())

    def test_public_origin_probe_checks_every_address_and_requires_201(self):
        docs = (ROOT / "deploy" / "README.md").read_text(encoding="utf-8")
        self.assertLess(docs.index("### Find every public origin"), docs.index("### Stage and register"))
        publish = next(block for block in docs.split("```") if "code=$(curl" in block)
        probe = publish[publish.index("\n(\n"):]
        self.assertNotIn(") &&", probe)  # The shell ignores set -e inside such a list.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "requests"
            self.add_fake(root / "fly", """\
                test "$2" != "$TEST_FLY_FAILS"
            """)
            self.add_fake(root / "curl", """\
                if [ "$1" = "-fsS" ]; then test "$2" != "$URL/$TEST_GET_FAILS"; exit; fi
                test "$6" = "-H" && test "$9" = "Content-Type: application/json" &&
                    test "${10}" = "--data" && test "${11}" = "{}" || exit 1
                origin=${12%/api/visits}
                test "$7" = "Origin: $origin" && test "${12}" = "$origin/api/visits" || exit 1
                printf '%s\\n' "$origin" >> "$TEST_REQUESTS"
                if [ "$origin" = "https://long.example" ]; then
                    printf '%s' "$TEST_LONG_STATUS"
                else
                    printf '201'
                fi
            """)
            env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "TEST_REQUESTS": str(log),
                   "URL": "https://short.example", "ORG": "org", "SPRITE": "mari",
                   "TEST_FLY_FAILS": "none", "TEST_GET_FAILS": "none",
                   "PUBLIC_ORIGINS": "https://short.example,https://long.example,https://custom.example"}
            for status, code in (("201", 0), ("403", 1)):
                with self.subTest(status=status):
                    log.write_text("")
                    result = subprocess.run(["sh", "-c", probe], env={**env, "TEST_LONG_STATUS": status},
                                            capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                    self.assertEqual(log.read_text().splitlines(), env["PUBLIC_ORIGINS"].split(","))
                    self.assertIn(f"https://long.example {status}", result.stdout)
                    self.assertEqual("All checks passed." in result.stdout, code == 0)
            for failure in ({"TEST_FLY_FAILS": "services"}, {"TEST_FLY_FAILS": "config"},
                            {"TEST_GET_FAILS": "healthz"}, {"TEST_GET_FAILS": "api/horse"}):
                with self.subTest(failure=failure):
                    log.write_text("")
                    result = subprocess.run(["sh", "-c", probe], env={**env, "TEST_LONG_STATUS": "201", **failure},
                                            capture_output=True, text=True, timeout=5)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("All checks passed.", result.stdout)
                    self.assertEqual(log.read_text(), "")

    @staticmethod
    def add_fake(path, body):
        path.write_text("#!/bin/sh\n" + textwrap.dedent(body))
        path.chmod(0o755)


if __name__ == "__main__":
    unittest.main()
