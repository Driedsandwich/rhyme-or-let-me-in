#!/bin/sh
# Install a staged release from inside the Sprite's shell.
set +x
set -eu
umask 077
exec 3>&2
exec >/dev/null 2>&1

fail() {
    printf '%s\n' "$1" >&3
    exit 1
}

if [ "$#" -ne 0 ] || [ -z "${HOME:-}" ]; then
    fail "Run sh deploy/install.sh from an unpacked release in the Sprite."
fi

release=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P) ||
    fail "Cannot locate the release."
state=$HOME/rhyme/state

command -v python3 || fail "Python 3 is required."
command -v sprite-env || fail "Run the installer inside the Sprite."
for relative in play.py mari/__init__.py static/index.html data/bank.json data/cmudict.dict; do
    [ -r "$release/$relative" ] || fail "The staged release is incomplete."
done

python3 -B -c 'import sqlite3, sys; sys.exit(sys.version_info < (3, 11))' ||
    fail "Python 3.11 or later with SQLite is required."
python3 -B "$release/play.py" --help ||
    fail "The staged app cannot start."
mkdir -p -- "$state" || fail "Cannot prepare the SQLite directory."

python3 -B - "$state" "$release" <<'PY' ||
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile

state, release = map(Path, sys.argv[1:])
settings_path = state / "mari.env"
names = (
    "MARI_PUBLIC_ORIGIN", "MARI_GATEWAY", "MARI_MODEL", "MARI_REASONING",
    "MARI_DAILY_CALLS", "MARI_MAX_CONNECTIONS", "MARI_POSTS_PER_MINUTE",
    "MARI_DAILY_VISITS", "MARI_HOUSE_COOLDOWN_SECONDS", "MARI_DAILY_HOUSE_VISITS",
)
try:
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
except FileNotFoundError:
    saved = {}
if not isinstance(saved, dict) or not all(isinstance(value, str) for value in saved.values()):
    sys.exit(f"The saved settings in {settings_path} are damaged. Fix or remove that file.")
settings = {name: os.environ[name] if name in os.environ else saved[name]
            for name in names if name in os.environ or name in saved}

command = ["python3", "-B", str(release / "play.py"), "--host", "0.0.0.0",
           "--port", "8080", "--db", str(state / "visits.sqlite3")]
if settings:
    command = ["env", *(f"{name}={value}" for name, value in settings.items()), *command]
subprocess.run(["sprite-env", "service", "register", "http", "--port", "8080",
                "--protocol", "http", "--restart", "always", "--", *command], check=True)

output = NamedTemporaryFile(mode="w", encoding="utf-8", dir=state, delete=False)
temporary = Path(output.name)
try:
    with output:
        json.dump(settings, output)
        output.write("\n")
    temporary.replace(settings_path)
finally:
    temporary.unlink(missing_ok=True)
PY
    fail "Service registration failed. Check the Sprite service status."
