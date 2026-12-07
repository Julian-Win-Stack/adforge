"""The settings on the cloud machine: the usual ones (adforge/settings.py), with Django's
errors printed to the logs. Copied into the backend image as adforge.cloud_settings
(deploy/backend.Dockerfile)."""

from adforge.settings import *  # noqa: F403

# With DEBUG off, Django sends a failed request's error only to the site admins by email,
# and there are none, so it would be lost. Print it to the container's log instead.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}

# Caddy sends a shared video's file once Django names it, with the byte ranges phones need to
# play it as it loads (chat/sharing.py, deploy/Caddyfile).
SHARED_FILES_SENT_BY_CADDY = True

# Share links name the app's public address, whichever address the owner made them on: the one
# in deploy/.env, else DJANGO_ALLOWED_HOSTS' first entry, as for manage.py invite links.
PUBLIC_APP_URL = PUBLIC_APP_URL or f"https://{ALLOWED_HOSTS[0]}"  # noqa: F405
