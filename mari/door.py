"""The roster and the outbound side of a house's HTTP door."""

from contextlib import closing, suppress
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import re
from socket import SHUT_RDWR
from threading import BoundedSemaphore, Event, Thread
import time
from urllib.parse import urlsplit


FIRST_KNOCK_TIMEOUT = 30
LATER_KNOCK_TIMEOUT = 15
REPLY_LIMIT = 4096
TURN_FIELDS = {"visit_id", "round", "verse", "must_rhyme_with", "used_lines", "last_reason"}


@dataclass(frozen=True)
class House:
    id: str
    name: str
    base_url: str
    intro: str

    def listing(self):
        return {"id": self.id, "name": self.name, "intro": self.intro}


def plain_line(value):
    return isinstance(value, str) and value.isprintable() and bool(value.strip())


def load_roster(path):
    entries = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError("The house roster must be a list.")
    houses = {}
    for entry in entries:
        if (not isinstance(entry, dict) or entry.keys() != {"id", "name", "base_url", "intro"}
                or not all(plain_line(value) for value in entry.values())):
            raise ValueError("Each house needs an id, name, base_url and one-line intro.")
        house = House(**entry)
        if house.id in houses:
            raise ValueError(f"Duplicate house id: {house.id}")
        url = urlsplit(house.base_url)
        allowed = url.scheme == "https" or (url.scheme == "http" and url.hostname == "127.0.0.1")
        if (not allowed or not url.hostname or url.port == 0 or url.username is not None
                or not re.fullmatch(r"[\x21-\x7e]+", house.base_url)
                or any(char in house.base_url for char in "?#\\")):
            raise ValueError(f"Use an HTTPS base URL for {house.id} (HTTP only on 127.0.0.1).")
        houses[house.id] = house
    return houses


def parse_reply(value):
    if isinstance(value, dict):
        if value == {"action": "let_in"}:
            return value
        line = value.get("line")
        if (value.keys() == {"action", "line"} and value["action"] == "answer"
                and isinstance(line, str) and line.isprintable()):
            return {"action": "answer", "line": line.strip()}
    return None


class DoorClient:
    def __init__(self):
        # A timed-out DNS lookup may still be finishing in the background.
        self.worker = BoundedSemaphore(1)

    def knock(self, house, turn, timeout):
        if timeout <= 0 or not self.worker.acquire(blocking=False):
            return None
        deadline = time.monotonic() + timeout
        url = urlsplit(house.base_url)
        connect = HTTPSConnection if url.scheme == "https" else HTTPConnection
        done = Event()
        sock = None
        reply = None

        def exchange():
            nonlocal sock, reply
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                with closing(connect(url.hostname, url.port, timeout=remaining)) as connection:
                    connection.connect()
                    sock = connection.sock
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return
                    sock.settimeout(remaining)
                    connection.request("POST", url.path.rstrip("/") + "/door",
                                       json.dumps(turn, ensure_ascii=False).encode("utf-8"),
                                       {"Content-Type": "application/json", "Accept": "application/json"})
                    with connection.getresponse() as response:
                        length = response.length
                        lengths = response.headers.get_all("Content-Length", [])
                        encodings = response.headers.get_all("Transfer-Encoding", [])
                        if (response.status != 200 or (length or 0) > REPLY_LIMIT
                                or len(lengths) > 1 or (lengths and length is None)
                                or len(encodings) > 1 or (encodings and (lengths or not response.chunked))):
                            return
                        data = response.read(REPLY_LIMIT + 1)
                        if len(data) <= REPLY_LIMIT and (length is None or len(data) == length):
                            reply = parse_reply(json.loads(data.decode("utf-8")))
            except (OSError, HTTPException, ValueError, RecursionError):
                return
            finally:
                self.worker.release()
                done.set()

        try:
            Thread(target=exchange, daemon=True).start()
        except RuntimeError:
            self.worker.release()
            return None
        if not done.wait(max(0, deadline - time.monotonic())):
            connection_socket = sock
            if connection_socket is not None:
                with suppress(OSError):
                    connection_socket.shutdown(SHUT_RDWR)
            return None
        return reply if time.monotonic() < deadline else None
