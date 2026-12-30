#!/usr/bin/env bash
# Prepare this machine for the test bench (spec #1590): a fresh Linux container (apt) or a
# Mac (Homebrew). It installs uv and the backend's Python, ffmpeg and Postgres when missing,
# makes a bench database, migrates it, loads a saved set when one is given, and prints the
# lines to paste to use the bench in your shell. Safe to run again.
#
#   scripts/bench/setup.sh [set folder]
#
# Settings (environment, all optional):
#   BENCH_DB          database name, user and password (default adforge_bench)
#   BENCH_MEDIA_ROOT  the bench's file store (default ~/adforge-bench/media)
#   BENCH_PG_PORT     Postgres port (default 5432)
# Paid keys are read from the environment as the app reads them (.env.example).
set -euo pipefail

SET_FOLDER="${1:-}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BACKEND="$ROOT/backend"
DB="${BENCH_DB:-adforge_bench}"
PORT="${BENCH_PG_PORT:-5432}"
MEDIA="${BENCH_MEDIA_ROOT:-$HOME/adforge-bench/media}"
OS="$(uname -s)"

say() { printf '\n== %s\n' "$*"; }
fail() { printf 'setup.sh: %s\n' "$*" >&2; exit 1; }

if [[ -n "$SET_FOLDER" ]]; then
  [[ -f "$SET_FOLDER/manifest.json" ]] || fail "$SET_FOLDER holds no saved set (no manifest.json)."
  SET_FOLDER="$(cd "$SET_FOLDER" && pwd)"
fi

as_root() {
  if [[ "$(id -u)" == 0 ]]; then "$@"; else sudo "$@"; fi
}

apt_install() {
  command -v apt-get >/dev/null || fail "No apt-get here: install $* yourself, then run this again."
  as_root env DEBIAN_FRONTEND=noninteractive apt-get update -qq
  as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@" >/dev/null
}

brew_install() {
  command -v brew >/dev/null || fail "No Homebrew here: install $* yourself, then run this again."
  brew install "$@"
}

install() {
  if [[ "$OS" == Darwin ]]; then brew_install "$@"; else apt_install "$@"; fi
}

say "uv and Python"
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
  command -v curl >/dev/null || install curl
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
PYTHON="$(sed -n 's/^requires-python *= *">=\([0-9.]*\)".*/\1/p' "$BACKEND/pyproject.toml")"
[[ -n "$PYTHON" ]] || fail "Can't read requires-python from backend/pyproject.toml."
uv python install "$PYTHON"
(cd "$BACKEND" && uv sync --python "$PYTHON")

say "ffmpeg"
command -v ffmpeg >/dev/null || install ffmpeg \
  || fail "Couldn't install ffmpeg. On Ubuntu it is in the universe repository: enable it and run this again."
ffmpeg -version | head -1

say "Postgres"
if [[ "$OS" == Darwin ]]; then
  command -v pg_ctl >/dev/null || { brew_install postgresql@16 && brew link --force postgresql@16; }
  brew services start postgresql@16 >/dev/null 2>&1 || true
  psql_admin() { psql -p "$PORT" -d postgres -v ON_ERROR_STOP=1 "$@"; }
else
  command -v pg_ctlcluster >/dev/null || apt_install postgresql-16 || apt_install postgresql
  if ! pg_isready -q -p "$PORT"; then
    as_root service postgresql start >/dev/null 2>&1 \
      || as_root pg_ctlcluster "$(ls /usr/lib/postgresql | sort -V | tail -1)" main start
  fi
  if [[ "$(id -u)" == 0 ]]; then
    psql_admin() { su postgres -c "psql -p $PORT -v ON_ERROR_STOP=1 $(printf '%q ' "$@")"; }
  else
    psql_admin() { sudo -u postgres psql -p "$PORT" -v ON_ERROR_STOP=1 "$@"; }
  fi
fi
for _ in $(seq 1 30); do pg_isready -q -p "$PORT" && break; sleep 1; done
pg_isready -q -p "$PORT" || fail "Postgres didn't start on port $PORT."
VERSION="$(psql_admin -tAc "SHOW server_version_num")"
(( VERSION >= 160000 )) \
  || fail "Postgres on port $PORT is $VERSION; the backend needs 16 or newer (postgresql.org/download)."

if [[ "$(psql_admin -tAc "SELECT 1 FROM pg_roles WHERE rolname = '$DB'")" != 1 ]]; then
  psql_admin -c "CREATE ROLE $DB LOGIN PASSWORD '$DB'"
fi
if [[ "$(psql_admin -tAc "SELECT 1 FROM pg_database WHERE datname = '$DB'")" != 1 ]]; then
  psql_admin -c "CREATE DATABASE $DB OWNER $DB"
fi

export DATABASE_URL="postgres://$DB:$DB@localhost:$PORT/$DB"
export MEDIA_ROOT="$MEDIA"
export BENCH_ALLOWED=1
export OPENAI_PICTURES_PER_MINUTE=30  # the live machine shares the account: docs/rate-limits.md
export ADFORGE_AZURE_PICTURES_PER_MINUTE=2  # and Azure's 10 a minute
unset AD_LIMIT_FROM
mkdir -p "$MEDIA"

say "Migrate"
(cd "$BACKEND" && uv run python manage.py migrate --verbosity 0)

if [[ -n "$SET_FOLDER" ]]; then
  say "Load $SET_FOLDER"
  HELD="$(psql_admin -d "$DB" -tAc "SELECT count(*) FROM chat_session")"
  if [[ "$HELD" != 0 ]]; then
    echo "Not loaded: the bench database already holds $HELD chat(s). To start over:"
    echo "  dropdb $DB && createdb -O $DB $DB  (as the postgres user), then run this again."
  else
    (cd "$BACKEND" && uv run python manage.py bench_load "$SET_FOLDER")
  fi
fi

(cd "$BACKEND" && uv run python manage.py bench_load --help >/dev/null)

cat <<EOF

The bench is ready. Paste these lines into each shell that runs it:

  cd $BACKEND
  export PATH="\$HOME/.local/bin:\$PATH"
  export DATABASE_URL=$DATABASE_URL
  export MEDIA_ROOT=$MEDIA
  export BENCH_ALLOWED=1
  export OPENAI_PICTURES_PER_MINUTE=30
  export ADFORGE_AZURE_PICTURES_PER_MINUTE=2
  unset AD_LIMIT_FROM

Then, for example: uv run python manage.py bench_load <set folder>
EOF
