#!/bin/sh
# Puts the built page, the website and Caddy's rules where the running door serves them. The
# `page` container (deploy/compose.yml) runs this once in every deploy, after the backend's step.
#   publish-page.sh         publish what this image holds; there is one backend, by its usual name
#   publish-page.sh beside  the same, but leave the door at the backend a side-by-side deploy
#                           pointed it to
#   publish-page.sh check   only say whether the door would take the new rules
#
# The page folder (a volume the door reads):
#   builds/<id>/site, website   one build
#   current                     a link to the served build: moving it switches everything at once
#   assets/                     the pages' /assets/ files (their names carry their hash), from
#                               this build and earlier ones. A tab opened before a deploy still
#                               asks for the old ones, so each stays 7 days past its last page.
set -eu
new=${NEW:-/srv/new}
page=${PAGE:-/srv/page}
rules=${RULES:-/etc/caddy}

# Broken rules stop here, with the old page and rules still in place.
caddy validate --config "$new/Caddyfile" --adapter caddyfile
if [ "${1:-publish}" = check ]; then exit 0; fi

build="$(date -u +%Y%m%d-%H%M%S)-$$"
mkdir -p "$page/assets" "$page/builds/$build"

# The files first, each moved into place whole; the page that names them comes after.
for file in "$new"/site/assets/*; do
  kept="$page/assets/$(basename "$file")"
  if [ ! -e "$kept" ]; then
    cp "$file" "$page/builds/$build/part"
    mv "$page/builds/$build/part" "$kept"
  fi
done
cp -R "$new/site" "$new/website" "$page/builds/$build/"

# A file's 7 days count from now for the page that leaves, however long ago it was built.
restart_the_seven_days() {
  for file in "$1"/site/assets/*; do
    if [ -e "$page/assets/$(basename "$file")" ]; then touch "$page/assets/$(basename "$file")"; fi
  done
}
if [ -e "$page/current" ]; then restart_the_seven_days "$page/current"; fi
restart_the_seven_days "$page/builds/$build"

# The rules wait for deploy.sh's `caddy reload`, or for the door's first start.
cp "$new/Caddyfile" "$rules/Caddyfile.new"
mv "$rules/Caddyfile.new" "$rules/Caddyfile"
if [ "${1:-publish}" != beside ]; then
  echo backend > "$rules/backend.new"
  mv "$rules/backend.new" "$rules/backend"
fi
ln -sfn "builds/$build" "$page/next"
mv -T "$page/next" "$page/current"
echo "Published the page ($build)"

# Clean up. The page is out by now, so a failure here never fails the deploy.
find "$page/assets" -type f -mtime +7 -exec rm -f {} + \
  || echo "Couldn't remove old page files; the next deploy tries again." >&2
for old in "$page"/builds/*; do
  [ "$old" = "$page/builds/$build" ] || rm -rf "$old" \
    || echo "Couldn't remove an old page; the next deploy tries again." >&2
done
