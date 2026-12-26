#!/usr/bin/env python3
"""Measure a quiet, disposable Rhyme or Let Me In deployment."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import math
import re
import statistics
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit


# https://docs.fly.io/sprites/concepts/lifecycle
SPRITES_IDLE_SECONDS = 30
IDLE_WAIT_SECONDS = SPRITES_IDLE_SECONDS + 15
WARM_REQUESTS = 30
CLIENTS = 20
PERSISTENCE_ATTEMPTS = 8
TIMEOUT_SECONDS = 15
WAKE_TIMEOUT_SECONDS = 105
RESTART_TIMEOUT_SECONDS = 180
MAX_BODY_BYTES = 2 * 1024 * 1024
HORSE = "/api/horse"
VISITS = "/api/visits"
PEER = "/api/peer-headers"
PEER_HEADERS = frozenset(name.lower() for name in (
    "CF-Connecting-IP", "Client-IP", "Fly-Client-IP", "Forwarded",
    "True-Client-IP", "X-Client-IP", "X-Forwarded-For", "X-Real-IP",
))


@dataclass
class Result:
    seconds: float
    status: int = None
    error: str = None
    payload: dict = None


def origin(value):
    try:
        url = urlsplit(value)
        port = url.port
        if (url.scheme in ("https", "http") and url.hostname and port != 0
                and url.username is None and url.password is None
                and url.path in ("", "/") and "?" not in value and "#" not in value
                and not any(character.isspace() for character in value)):
            return url
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Use an HTTP(S) origin without credentials, path or query.")


def nonnegative_seconds(value):
    try:
        number = float(value)
        if math.isfinite(number) and number >= 0:
            return number
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Use a finite, nonnegative number of seconds.")


def request(url, path, *, method="GET", expected=200, timeout=TIMEOUT_SECONDS):
    connection_type = HTTPSConnection if url.scheme == "https" else HTTPConnection
    connection = connection_type(url.hostname, url.port, timeout=timeout)
    status, error, payload = None, None, None
    started = time.perf_counter()
    try:
        connection.request(method, path, body=b"{}" if method == "POST" else None,
                           headers={"Accept": "application/json", "Connection": "close",
                                    "Content-Type": "application/json"})
        with connection.getresponse() as response:
            status = response.status
            if status == expected:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    error = "body_too_large"
                elif response.length:
                    error = "incomplete_response"
                elif response.headers.get_content_type() != "application/json":
                    error = "unexpected_content_type"
            else:
                error = "http_" + str(status)
        seconds = time.perf_counter() - started
        if error is None:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                error = "invalid_payload"
    except TimeoutError:
        seconds, error = time.perf_counter() - started, "timeout"
    except (OSError, HTTPException, UnicodeError) as exc:
        seconds = time.perf_counter() - started
        error = "incomplete_response" if isinstance(exc, HTTPException) else "transport"
    except (ValueError, RecursionError):
        seconds, error = time.perf_counter() - started, "invalid_json"
    finally:
        connection.close()
    return Result(seconds, status, error, payload)


def horse_request(url, timeout=TIMEOUT_SECONDS):
    result = request(url, HORSE, timeout=timeout)
    if result.error is None:
        horse = result.payload
        if (type(horse.get("wins")) is not int or type(horse.get("losses")) is not int
                or not isinstance(horse.get("ornaments"), list)):
            result.error = "invalid_horse"
    return result


def summarize(results):
    failures = Counter(result.error for result in results if result.error is not None)
    return {"attempted": len(results), "successes": len(results) - sum(failures.values()),
            "errors": sum(failures.values()), "errors_by_kind": dict(sorted(failures.items()))}


def read_peer_headers(url):
    result = request(url, PEER)
    if result.status == 404:
        return {"status": "unavailable", "names": None, "error": result.error}
    if result.error:
        return {"status": "failed", "names": None, "error": result.error}
    names = result.payload.get("names")
    if not isinstance(names, list) or any(
        not isinstance(name, str) or name.lower() not in PEER_HEADERS for name in names
    ):
        return {"status": "failed", "names": None, "error": "invalid_peer_names"}
    return {"status": "observed", "names": sorted({name.lower() for name in names}),
            "error": None}


def ornament(payload):
    award = payload.get("award")
    if (payload.get("outcome") == "came_in" and isinstance(award, dict)
            and isinstance(award.get("id"), str) and award.get("id") == payload.get("ornament")):
        return award["id"]
    return None


def persistence(url, command):
    report = {"status": "skipped", "survived": None, "error": "restart_command_missing",
              "requests": 0}
    if not command:
        return report

    def check(path, **kwargs):
        report["requests"] += 1
        return request(url, path, **kwargs)

    def finish(status, error=None, survived=None):
        report.update(status=status, error=error, survived=survived)
        return report

    visit = check(VISITS, method="POST", expected=201)
    if visit.error:
        return finish("failed", visit.error)
    visit_id = visit.payload.get("id")
    if not isinstance(visit_id, str) or re.fullmatch(r"[0-9a-f]{32}", visit_id) is None:
        return finish("failed", "invalid_visit_id")
    path = f"{VISITS}/{visit_id}"
    before = check(path + "/let-in", method="POST")
    if before.error:
        return finish("failed", before.error)
    mark = ornament(before.payload)
    if mark is None or before.payload.get("id") != visit_id:
        return finish("failed", "ornament_missing_before_restart")

    try:
        subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=RESTART_TIMEOUT_SECONDS, check=True)
    except (OSError, subprocess.SubprocessError):
        return finish("failed", "restart_command_failed")

    for attempt in range(PERSISTENCE_ATTEMPTS):
        if attempt:
            time.sleep(1)
        after = check(path)
        if after.error is None:
            if after.payload.get("id") == visit_id and ornament(after.payload) == mark:
                return finish("checked", survived=True)
            return finish("checked", "ornament_changed_or_missing", survived=False)
        if after.status == 404:
            return finish("checked", "visit_missing_after_restart", survived=False)
        if after.error not in {"timeout", "transport", "incomplete_response",
                               "http_502", "http_503", "http_504"}:
            break
    return finish("failed", after.error)


def measure(url, idle_wait, restart_command):
    baseline = horse_request(url, WAKE_TIMEOUT_SECONDS)
    time.sleep(idle_wait)
    wake = horse_request(url, WAKE_TIMEOUT_SECONDS)
    warm = [horse_request(url) for _ in range(WARM_REQUESTS)]
    durations = sorted(result.seconds for result in warm if result.error is None)
    warm_report = summarize(warm)
    warm_report.update(
        median_seconds=round(statistics.median(durations), 6) if durations else None,
        p95_seconds=round(durations[math.ceil(0.95 * len(durations)) - 1], 6)
        if durations else None,
    )
    peer = read_peer_headers(url)
    start = threading.Barrier(CLIENTS)

    def concurrent_request(_):
        start.wait()
        return horse_request(url)

    with ThreadPoolExecutor(max_workers=CLIENTS) as workers:
        concurrent = summarize(list(workers.map(concurrent_request, range(CLIENTS))))

    saved = persistence(url, restart_command)
    success = (baseline.error is None and wake.error is None and warm_report["errors"] == 0
               and concurrent["errors"] == 0 and peer["status"] == "observed"
               and saved["survived"] is True)
    return {
        "schema_version": 1,
        "ok": success,
        "requests": 3 + WARM_REQUESTS + CLIENTS + saved["requests"],
        "first_after_idle": {
            "wait_seconds": idle_wait,
            "sleep_state_verified": False,
            "baseline_error": baseline.error,
            "http_status": wake.status,
            "seconds": round(wake.seconds, 6) if wake.error is None else None,
            "error": wake.error,
        },
        "warm": warm_report,
        "peer_headers": peer,
        "sqlite_persistence": saved,
        "concurrency": {"clients": CLIENTS, **concurrent},
    }


def show_table(report):
    first, warm = report["first_after_idle"], report["warm"]
    peer, saved, concurrent = (report[k] for k in
                               ("peer_headers", "sqlite_persistence", "concurrency"))
    names = ", ".join(peer["names"] or []) if peer["status"] == "observed" else peer["status"]
    rows = (
        ("First after idle (s)", first["seconds"] if first["error"] is None else first["error"]),
        ("Warm median / p95 (s)", f"{warm['median_seconds']} / {warm['p95_seconds']}"),
        ("Warm errors", f"{warm['errors']}/{warm['attempted']}"),
        ("Peer header names", names or "(none)"),
        ("SQLite ornament", saved["error"] or ("survived" if saved["survived"] else saved["status"])),
        (f"Concurrent errors ({CLIENTS})", f"{concurrent['errors']}/{concurrent['attempted']}"),
        ("HTTP attempts", report["requests"]),
    )
    print("| Check | Result |\n|---|---|", file=sys.stderr)
    for label, value in rows:
        print(f"| {label} | {value} |", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", type=origin, metavar="URL")
    parser.add_argument("--idle-wait", type=nonnegative_seconds, default=IDLE_WAIT_SECONDS,
                        metavar="SECONDS", help=f"idle period (default {IDLE_WAIT_SECONDS}s)")
    parser.add_argument("--dry-run", action="store_true", help="print the plan and exit")
    parser.add_argument("--restart-command", nargs=argparse.REMAINDER, metavar="ARG",
                        help="restart command and its arguments, placed last (no shell)")
    args = parser.parse_args()
    if args.restart_command == []:
        parser.error("--restart-command requires a command")
    if args.dry_run:
        maximum = 3 + WARM_REQUESTS + CLIENTS
        print(f"Read {HORSE}, wait {args.idle_wait:g}s without traffic, then time the first read.")
        print(f"Take {WARM_REQUESTS} sequential warm samples, read {PEER}, "
              f"and send one read each from {CLIENTS} concurrent clients.")
        if args.restart_command:
            maximum += 2 + PERSISTENCE_ATTEMPTS
            print("Create a visit, pin an ornament, run the supplied restart command, and "
                  "check the same visit and ornament again.")
        else:
            print("Skip the SQLite restart check because no restart command was supplied.")
        print(f"Up to {maximum} app HTTP attempts when run. Dry run sends zero requests.")
        return 0

    report = measure(args.url, args.idle_wait, args.restart_command)
    print(json.dumps(report, indent=2))
    show_table(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
