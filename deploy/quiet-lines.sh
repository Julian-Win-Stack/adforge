#!/usr/bin/env bash
# Prints the lines of deploy/quiet-deploys.txt that only one of two commits has, so a deploy
# knows it must wait for a quiet app: deploy/quiet-lines.sh <commit running now> <commit to deploy>
# Those are the lines the deploy adds, and, going back to older code or over to another branch,
# the ones it takes away: the two versions can't run together in that direction either.
# Prints nothing when there are none. Exits 2 when it can't tell, which is never the same as none.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# -ne 2 ]]; then
  echo "usage: deploy/quiet-lines.sh <commit running now> <commit to deploy>" >&2
  exit 2
fi
for commit in "$1" "$2"; do
  if ! git rev-parse -q --verify --end-of-options "$commit^{commit}" > /dev/null; then
    echo "Couldn't read deploy/quiet-deploys.txt: one of the two commits isn't in this copy of the code." >&2
    exit 2
  fi
done
# --text and the plain options keep a machine's own git settings out of what is read.
changes=$(git diff --no-ext-diff --no-textconv --no-color --text -U0 "$1" "$2" -- deploy/quiet-deploys.txt) || exit 2
# Past the first @@, so the file's own "+++" name line isn't read as a line of it.
awk '/^@@/ { inside = 1; next } inside && /^[-+]/ { line = substr($0, 2); if (line !~ /^[[:space:]]*(#[[:space:]]|#?$)/) print line }' <<< "$changes"
