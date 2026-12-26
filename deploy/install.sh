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

python3 -B -c 'import sqlite3, sys; sys.exit(sys.version_info < (3, 9))' ||
    fail "Python 3.9 or later with SQLite is required."
help=$(python3 -B "$release/play.py" --help) ||
    fail "The staged app cannot start."
printf '%s\n' "$help" | grep -q -- '--host' ||
    fail "Apply PLAY_CHANGES.md to the staged copy before installing."
mkdir -p -- "$state" || fail "Cannot prepare the SQLite directory."

# Registration replaces the same named service. All releases share the same DB.
sprite-env service register http --port 8080 --protocol http --restart always -- \
    python3 -B "$release/play.py" --host 0.0.0.0 --port 8080 --db "$state/visits.sqlite3" ||
    fail "Service registration failed. Check the Sprite service status."
