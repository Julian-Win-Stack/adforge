# What the door serves, and nothing of the door itself: the frontend built once, the website,
# Caddy's rules (deploy/Caddyfile) and the script that publishes them (deploy/publish-page.sh).
# The `page` service in deploy/compose.yml, built from the repo root. The door (`web`) is Caddy's
# own image, so a new page never restarts it.
# CADDY_IMAGE comes from compose.yml, the door's own version, so the rules are checked by the
# Caddy that will run them.
ARG CADDY_IMAGE
FROM node:24 AS page
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ .
# The frontend's test helpers are type-checked during the build.
COPY backend/tests/fixtures/sent_list.json /app/backend/tests/fixtures/sent_list.json
RUN npm run build

FROM ${CADDY_IMAGE}
COPY --from=page /app/frontend/dist /srv/new/site
# The website (website/, deploy/Caddyfile) with the app's own fonts.
COPY website/ /srv/new/website/
COPY frontend/src/fonts/inter.woff2 frontend/src/fonts/bricolage-grotesque.woff2 /srv/new/website/fonts/
COPY deploy/Caddyfile /srv/new/Caddyfile
COPY deploy/publish-page.sh /usr/local/bin/publish-page.sh
ENTRYPOINT ["publish-page.sh"]
CMD ["publish"]
