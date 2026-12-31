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

status=0
python3 -B - "$state" "$release" <<'PY' || status=$?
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


def config_error(message):
    with os.fdopen(3, "w") as diagnostics:
        print(f"{settings_path}: {message}", file=diagnostics)
    sys.exit(2)


try:
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
except FileNotFoundError:
    saved = {}
except json.JSONDecodeError as error:
    config_error(f"Invalid JSON at line {error.lineno}, column {error.colno}.")
except (OSError, ValueError, RecursionError):
    config_error("The settings must be readable UTF-8 JSON.")
if not isinstance(saved, dict):
    config_error("The settings must be a JSON object.")
for name, value in saved.items():
    field = name if name in names else "A setting"
    if not isinstance(value, str) or "\0" in value:
        config_error(f"{field} must be a string without NUL characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        config_error(f"{field} must contain valid Unicode text.")
settings = {name: os.environ[name] if name in os.environ else saved[name]
            for name in names if name in os.environ or name in saved}

# Use the staged app's startup validation with the exact effective settings.
os.environ.update(settings)
sys.path.insert(0, str(release))
from play import check_config

try:
    check_config()
except ValueError as error:
    config_error(str(error))

database = Path(os.environ.get("MARI_DB") or state / "visits.sqlite3")
if not database.is_absolute() or not database.parent.is_dir() or database.is_dir():
    config_error("MARI_DB needs an absolute database file path in an existing directory.")
command = ["python3", "-B", str(release / "play.py"), "--host", "0.0.0.0",
           "--port", "8080", "--db", str(database)]
if settings:
    command = ["env", *(f"{name}={value}" for name, value in settings.items()), *command]

# Write the settings first. A full disk then stops the install before the service changes.
output = NamedTemporaryFile(mode="w", encoding="utf-8", dir=state, delete=False)
temporary = Path(output.name)
try:
    with output:
        json.dump(settings, output)
        output.write("\n")
    subprocess.run(["sprite-env", "service", "register", "http", "--port", "8080",
                    "--protocol", "http", "--restart", "always", "--", *command], check=True)
    temporary.replace(settings_path)
finally:
    temporary.unlink(missing_ok=True)
PY
case "$status" in
    0) ;;
    2) exit 1 ;;
    *) fail "Service registration failed. Check the Sprite service status." ;;
esac
