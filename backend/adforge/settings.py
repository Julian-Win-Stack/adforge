import os
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import dj_database_url
import django_stubs_ext
from celery.schedules import crontab

from gateway.catalog import PRODUCER_MODEL as DEFAULT_PRODUCER_MODEL
from gateway.catalog import PRODUCER_MODELS

# Lets admin and other Django classes take type parameters at runtime, for mypy.
django_stubs_ext.monkeypatch()

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-not-secret")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,backend").split(",")
# The app's public address, such as https://app.example.com: share links always name it, even
# when made on another address the app answers. Blank: the address the request came in on.
PUBLIC_APP_URL = os.environ.get("PUBLIC_APP_URL", "")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "accounts",
    "chat",
    "jobs",
    "gateway",
    "agents",
    "bench",
    "activity",
    "outreach",
    "deploys",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "activity.staff_looks.RememberStaffAddresses",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "adforge.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "adforge.wsgi.application"

DATABASES = {
    "default": dj_database_url.config(
        default="postgres://adforge:adforge@localhost:5432/adforge",
    )
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"
LANGUAGE_CODE = "en-us"

STATIC_URL = "static/"
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", BASE_DIR / "media"))
# Who sends a shared video's file (spec #1330): Django itself here, or, on the cloud machine,
# Caddy, which Django tells which file (chat/sharing.py, deploy/Caddyfile).
SHARED_FILES_SENT_BY_CADDY = False

# Accounts by invite (spec #1211): every API call needs a signed-in person, or a script on
# this machine holding ADFORGE_MACHINE_KEY (accounts/auth.py). The machine-key class comes
# first so a request with neither gets 401, not 403.
ADFORGE_MACHINE_KEY = os.environ.get("ADFORGE_MACHINE_KEY", "")
# The free ad limit (spec #1535): empty is off; an ISO-8601 time turns it on from that moment
# for every account that is not staff (accounts/ad_limit.py).
AD_LIMIT_FROM = os.environ.get("AD_LIMIT_FROM", "")
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "accounts.auth.MachineKeyAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_THROTTLE_RATES": {
        "sign-in": "10/min",
        # The public pay link (accounts/api.py:PayLink): each try can make a Stripe Customer.
        "pay-link": "10/min",
        # The page's activity reports (activity/api.py): per account, and per IP address on a
        # shared video's page.
        "seen": "120/min",
        # Parts of a screen recording (activity/screens.py), per account: one every 5 s a tab.
        "seen-screen": "120/min",
        "shared-seen": "60/min",
        # The same from the pages before sign-in (activity/api.py:DoorSeen), per IP address.
        "door-seen": "60/min",
        # Someone is using a page (activity/api.py:Touched), per IP address: 3 a minute a tab.
        "touch": "60/min",
        # Answers under a shared video (activity/api.py:SharedQuestion): each mails staff.
        "shared-answer": "20/min",
        # A shop's own link (outreach/api.py), per IP address: opening it, looking at a pasted
        # product page, and Make my ad. Also a chat's address opened signed out.
        "shop-link": "30/min",
    },
}
# Recording what shop owners do (spec #1766, activity/recording.py). Off ("0"), nothing new
# is stored and the page is told not to record.
ACTIVITY_RECORDING = os.environ.get("ACTIVITY_RECORDING", "1") != "0"
# Recording shop owners' screens while they use the app (activity/screens.py), for staff to
# watch on Activity. "0" records none; it is also off with ACTIVITY_RECORDING.
SCREEN_RECORDINGS = os.environ.get("SCREEN_RECORDINGS", "1") != "0"
# The one address every email to staff goes to (accounts/emails.py). Unset, each goes to every
# active staff account.
STAFF_ALERTS_TO = os.environ.get("STAFF_ALERTS_TO", "").strip()
# Emails to staff when a shop signs up, gets its first ad, or visits the app (spec #1766,
# activity/staff_mail.py and visit_mail.py). Off ("0"), none go.
ACTIVITY_ALERTS = os.environ.get("ACTIVITY_ALERTS", "1") != "0"
# Emails to staff when a shop gets stuck (spec #1830, activity/stuck_alerts.py): the agent
# stopped, no answer, ads late, out of money, and the rest. Off ("0"), none go; the health page
# (/api/health/) answers either way.
STUCK_ALERTS = os.environ.get("STUCK_ALERTS", "1") != "0"
# The email to a shop owner when the ads they picked are ready (spec #1787). "0" sends none,
# and the wait box then names no email. Without PUBLIC_APP_URL it is off too: no link to give.
READY_EMAILS = os.environ.get("READY_EMAILS", "1") != "0"
SESSION_COOKIE_AGE = 30 * 24 * 60 * 60
# A forgot-password link works for a day (accounts/emails.py).
PASSWORD_RESET_TIMEOUT = 24 * 60 * 60

# Email (ticket #1493): confirm-your-email and reset-password links, sent through Resend's
# SMTP with the API key as the password. Without a key the emails are printed instead.
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "")
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "AdForge <hello@adforge.media>")
# Payments (spec #1544): the founding offer is on only with a Stripe secret key set and the
# free ad limit on (accounts/founding_offer.py:is_on). The webhook secret checks Stripe's
# calls to /api/auth/stripe-webhook/ (accounts/payments.py).
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")


def _mailer(timeout: int) -> dict[str, Any]:
    if not RESEND_API_KEY:
        return {"BACKEND": "django.core.mail.backends.console.EmailBackend"}
    return {
        "BACKEND": "django.core.mail.backends.smtp.EmailBackend",
        "OPTIONS": {
            "host": "smtp.resend.com",
            "port": 587,
            "use_tls": True,
            "username": "resend",
            "password": RESEND_API_KEY,
            "timeout": timeout,
        },
    }


# "with_video" is for the worker's emails that carry an ad: Resend answers a big one slowly.
MAILERS = {"default": _mailer(10), "with_video": _mailer(60)}
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
# Caddy ends https in front of Django and says so in X-Forwarded-Proto.
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get(
        "DJANGO_CSRF_TRUSTED_ORIGINS",
        ",".join(f"https://{host}" for host in ALLOWED_HOSTS),
    ).split(",")
    if origin.strip()
]

CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://localhost:6379/0")
# One cache for every gunicorn worker, so the sign-in limit (10 tries a minute) counts across
# them and survives a restart: the same Redis, another database. Tests keep Django's own.
if "pytest" not in sys.modules:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": os.environ.get("CACHE_URL", CELERY_BROKER_URL.rsplit("/", 1)[0] + "/1"),
        }
    }
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
# How long Redis waits for a task to finish before it hands it out again. Its default, one
# hour, is shorter than a scene step can run (a scene agent's renders, and owner notes that
# keep it going), so a second copy would film and pay again beside the first (fix triage
# SA8). What a stopped worker leaves is dealt with as a worker starts alone
# (carry_on_after_the_worker_starts) and by the every-minute checks (fail_dead_steps), not by
# this. Celery reads it from here for the Redis broker.
CELERY_BROKER_TRANSPORT_OPTIONS = {
    "visibility_timeout": int(os.environ.get("CELERY_VISIBILITY_TIMEOUT_SECONDS", 12 * 60 * 60))
}
# Whether only one session may make an ad at a time on this machine (see
# another_session_is_busy). Off for a run of several ads at once (scripts/ad-runs/README.md).
ONE_AD_AT_A_TIME = os.environ.get("ONE_AD_AT_A_TIME", "1").strip() != "0"

# Keep real photos found inside graphics on a shop's product page.
GRAPHIC_CUTS = os.environ.get("GRAPHIC_CUTS", "1").strip() != "0"

# Read stated dimensions from the product listing when the page gives no single size.
LISTING_PRODUCT_SIZE = os.environ.get("LISTING_PRODUCT_SIZE", "1").strip() != "0"
ROUGH_PRODUCT_SIZE = os.environ.get("ROUGH_PRODUCT_SIZE", "1").strip() != "0"
PRODUCT_SIZE_GUESS = os.environ.get("PRODUCT_SIZE_GUESS", "1").strip() != "0"

# Screen the accepted page's numbered customer photos in the background.
CUSTOMER_PHOTOS = os.environ.get("CUSTOMER_PHOTOS", "1").strip() != "0"

# New plans use H3's voice. The opt-out remains only until the old-provider contract.

# How often a working producer says it is still alive, and how long it can go unseen before
# it is taken for dead and started again.
# Quality checks (CONTEXT.md) look at something already produced, such as a clip. On unless
# QUALITY_CHECKS=0; it switches off the clip judge (and its remakes), the clip judge's share
# of clip cost estimates.
# Planning checks always run, and so does the B-roll starting picture check, which nothing
# switches off (Julian 15 Oct 14:53: "hardcode the check in the app to always turn it on").
QUALITY_CHECKS = os.environ.get("QUALITY_CHECKS", "1") == "1"

SIDE_CHECK_BEFORE_DRAW = os.environ.get("SIDE_CHECK_BEFORE_DRAW", "1").strip() != "0"
SIDE_CHECK_AFTER_DRAW = os.environ.get("SIDE_CHECK_AFTER_DRAW", "1").strip() != "0"
BIGGER_PHOTO_BEFORE_DRAW = os.environ.get("BIGGER_PHOTO_BEFORE_DRAW", "1").strip() != "0"

# A pictures-only test (issue #1593): with STOP_BEFORE_FILMING=1 the Producer's film tool pays
# for no clip and answers that the pictures are the result (agents/one_agent_filming.py). For
# test machines only; never set where shop owners use the app.
STOP_BEFORE_FILMING = os.environ.get("STOP_BEFORE_FILMING", "0").strip() == "1"

# A film call for a tiny product small in its starting picture, with no pinned last frame, is
# refused before anything is paid (#1630, ADR 0033). On unless TINY_FILM_BLOCK=0; the size fact
# in the starting picture's answer is told either way.
TINY_FILM_BLOCK = os.environ.get("TINY_FILM_BLOCK", "1").strip() != "0"
POSE_FIT_BEFORE_PASTE = os.environ.get("POSE_FIT_BEFORE_PASTE", "1").strip() != "0"

# One optional zoom of a small product after drawing from its real photo (#1896).
ZOOM_SMALL_AFTER_DRAW = os.environ.get("ZOOM_SMALL_AFTER_DRAW", "1").strip() != "0"

# A real product pasted into a drawn picture is relit once to the picture's light by a picture
# model at fal (jobs/paste_relight.py, spec #1640 part 6). On unless RELIGHT=0; with it off, or
# with no FAL_KEY, the plain paste is kept and nothing is said.
RELIGHT = os.environ.get("RELIGHT", "1").strip() != "0"

# The page shows the first Ideas card's words as the Producer writes them
# (specs #1567 and #1817). LIVE_CARD_WORDS=0 makes the page wait for the finished card.
LIVE_CARD_WORDS = os.environ.get("LIVE_CARD_WORDS", "1").strip() != "0"

# The sharpening model that enlarges a small shop photo before a close frame is cut from it
# (jobs/sharpen.py). The backend image downloads its weights here; the threads it may use.
SHARPEN_WEIGHTS = os.environ.get("SHARPEN_WEIGHTS", "/opt/models/RealESRGAN_x2plus.pth")
SHARPEN_THREADS = int(os.environ.get("SHARPEN_THREADS", "2"))
# The cut-out model that finds the product's solid body in a shop photo (jobs/product_cut_out.py,
# BiRefNet general lite, MIT). The backend image downloads its weights here.
CUT_OUT_WEIGHTS = os.environ.get("CUT_OUT_WEIGHTS", "/opt/models/birefnet-general-lite.onnx")
# Held during each of its runs, so the machine has one at a time. Workers in separate containers
# need it in a folder they share (deploy/compose.yml).
CUT_OUT_LOCK = os.environ.get("CUT_OUT_LOCK") or os.path.join(
    tempfile.gettempdir(), "adforge-cut-out.lock"
)

PRODUCER_HEARTBEAT_SECONDS = 30.0
PRODUCER_DEAD_AFTER_SECONDS = 120.0


def producer_model_from_env(environ: Mapping[str, str]) -> str:
    model = environ.get("PRODUCER_MODEL", DEFAULT_PRODUCER_MODEL)
    if model not in PRODUCER_MODELS:
        accepted = ", ".join(PRODUCER_MODELS)
        raise ValueError(f"Unknown PRODUCER_MODEL {model!r}. Choose one of: {accepted}.")
    return model


PRODUCER_MODEL = producer_model_from_env(os.environ)
GPT_PRODUCER_CACHE_MARKS = os.environ.get("GPT_PRODUCER_CACHE_MARKS", "0").strip() == "1"
PRODUCER_SUMMARY_IDLE_SECONDS = int(os.environ.get("PRODUCER_SUMMARY_IDLE_SECONDS", "240"))
PRODUCER_SUMMARY_MIN_INPUT_TOKENS = int(
    os.environ.get("PRODUCER_SUMMARY_MIN_INPUT_TOKENS", "200000")
)
PRODUCER_SUMMARY_SAFETY_INPUT_TOKENS = int(
    os.environ.get("PRODUCER_SUMMARY_SAFETY_INPUT_TOKENS", "800000")
)
PRODUCER_SUMMARY_SAFETY_PICTURES = int(os.environ.get("PRODUCER_SUMMARY_SAFETY_PICTURES", "500"))
# Where pictures go inside the request (Bedrock, which refuses a request over 32 MB), the most
# picture megabytes a Producer request carries, and how many are left once the oldest leave
# (spec #1745).
PRODUCER_PICTURES_MOST_MB = float(os.environ.get("PRODUCER_PICTURES_MOST_MB", "26"))
PRODUCER_PICTURES_LEFT_MB = float(os.environ.get("PRODUCER_PICTURES_LEFT_MB", "12"))
# A scene's newest drawing leaves only while more than this is left; "oldest" lets every
# picture that may leave go oldest first instead of by groups (agents/picture_room.py:choose).
PRODUCER_PICTURES_CURRENT_MB = float(os.environ.get("PRODUCER_PICTURES_CURRENT_MB", "18"))
PRODUCER_PICTURES_LEAVE_ORDER = os.environ.get("PRODUCER_PICTURES_LEAVE_ORDER", "groups")
# The last net: the most megabytes one whole Producer request may take there.
PRODUCER_REQUEST_MOST_MB = float(os.environ.get("PRODUCER_REQUEST_MOST_MB", "30"))
# GPT Producer turns use picture counts. Azure accepts at most 50 pictures per request.
PRODUCER_PICTURES_MOST_COUNT = min(50, int(os.environ.get("PRODUCER_PICTURES_MOST_COUNT", "50")))
PRODUCER_PICTURES_LEFT_COUNT = int(os.environ.get("PRODUCER_PICTURES_LEFT_COUNT", "25"))
PRODUCER_PICTURES_CURRENT_COUNT = int(os.environ.get("PRODUCER_PICTURES_CURRENT_COUNT", "35"))
# How often a producer waiting on its model call looks whether the shop owner cut the turn
# (agents/cut.py). Pause stops the wait within this many seconds.
CUT_POLL_SECONDS = 0.5
# How long a producer copy sent but not yet started may wait in the queue before it is taken
# for lost and sent again. A full queue holds copies for minutes, and a copy sent again
# meanwhile only quits as it starts.
PRODUCER_UNSTARTED_AFTER_SECONDS = 900.0
# The same for a scene step. One that has died no longer keeps its session busy, so another
# session may start.
STEP_HEARTBEAT_SECONDS = 30.0
STEP_DEAD_AFTER_SECONDS = 120.0
# How long a step a worker took can go unseen before it is failed, so its scene can be made
# again: its worker was killed. Its heartbeat beats on a thread of its own, so a long paid
# render keeps it seen (Julian 2026-10-22, 5 minutes).
STEP_FAILED_AFTER_SECONDS = 300.0
# How long a scene step sent to the workers may go untaken before it is looked for in the queue,
# and sent again when it isn't there: the worker that was handed it was killed
# (agents/tasks.py:_send_lost_steps_again).
STEP_UNTAKEN_AFTER_SECONDS = 120.0
CELERY_BEAT_SCHEDULE = {
    "mail-staff-about-shops": {
        "task": "activity.tasks.mail_staff_about_shops",
        "schedule": 60.0,
    },
    # The worker's check-in for the health page (spec #1830 A9, activity/health.py).
    "health-check-in": {
        "task": "activity.tasks.check_in",
        "schedule": 60.0,
    },
    # The stuck alerts (spec #1830): the agent stopped, no answer, ads late, and the rest.
    "mail-staff-when-shops-get-stuck": {
        "task": "activity.tasks.mail_staff_when_shops_get_stuck",
        "schedule": 60.0,
    },
    # Watch emails about shared video links (spec #1971).
    "mail-staff-when-shared-videos-are-watched": {
        "task": "activity.tasks.mail_staff_when_shared_videos_are_watched",
        "schedule": 60.0,
    },
    # New emails from shops (spec #2012): the backup for Instantly telling us at once. A check
    # nobody took within its half minute is dropped, so a busy worker never faces a pile.
    "check-mailboxes": {
        "task": "outreach.tasks.check_mailboxes",
        "schedule": 30.0,
        "options": {"expires": 30},
    },
    "make-ads-by-itself": {
        "task": "outreach.tasks.make_ads_by_itself",
        "schedule": 15.0,
        "options": {"expires": 15},
    },
    "send-follow-ups": {
        "task": "outreach.tasks.send_follow_ups",
        "schedule": 300.0,
        "options": {"expires": 300},
    },
    "retry-outreach-emails": {
        "task": "outreach.tasks.retry_emails",
        "schedule": 600.0,
        "options": {"expires": 600},
    },
    "keep-instantly-telling-us": {
        "task": "outreach.tasks.keep_instantly_telling_us",
        "schedule": 600.0,
        "options": {"expires": 600},
    },
    # Within about a minute of the picked ads' last finished video (spec #1787).
    "mail-owners-ads-ready": {
        "task": "activity.tasks.mail_owners_ads_ready",
        "schedule": 60.0,
    },
    "restart-dead-producers": {
        "task": "agents.tasks.restart_dead_producers",
        "schedule": 60.0,
    },
    "fail-dead-steps": {
        "task": "agents.tasks.fail_dead_steps",
        "schedule": 60.0,
    },
    "recover-page-branding": {
        "task": "jobs.tasks.recover_page_branding",
        "schedule": 60.0,
    },
    # Julian, Dec 15 2026 (#1751): clip snapshots older than 7 days go every night, 3:17 AM
    # Pacific, when few ads are made.
    "delete-old-clip-snapshots": {
        "task": "jobs.tasks.delete_old_clip_snapshots",
        "schedule": crontab(hour=11, minute=17),
    },
    # Pictures' copies as Bedrock requests carry them, not used for 7 days, at 3:27 AM Pacific.
    "delete-old-sent-pictures": {
        "task": "jobs.tasks.delete_old_sent_pictures",
        "schedule": crontab(hour=11, minute=27),
    },
    # Screen recordings older than 30 days, at 3:37 AM Pacific.
    "delete-old-screen-recordings": {
        "task": "activity.tasks.delete_old_screen_recordings",
        "schedule": crontab(hour=11, minute=37),
    },
}


# Codex Cloud refuses environment names that start with AZURE_ (Julian, Dec 19 2026), so each
# Azure setting is read as ADFORGE_AZURE_<name> first, then by its old name, which the live
# boxes' .env still uses. Each setting falls back on its own: set an account's settings all
# under the new names or all under the old ones, or a key may pair with another account's address.
_OLD_AZURE_NAMES = {
    "OPENAI_KEY": "AZUREE_OPENAI_KEY",
    "OPENAI_BASE_URL": "AZUREE_OPENAI_BASE_URL",
    "SECOND_KEY": "AZURE_OPENAI_SECOND_KEY",
    "SECOND_BASE_URL": "AZURE_OPENAI_SECOND_BASE_URL",
    "SECOND_MODELS": "AZURE_OPENAI_SECOND_MODELS",
    "PICTURES_DEPLOYMENT": "AZURE_OPENAI_PICTURES_DEPLOYMENT",
    "MAX_INPUT_TOKENS": "AZURE_OPENAI_MAX_INPUT_TOKENS",
}


def azure_setting(environ: Mapping[str, str], name: str) -> str:
    """An Azure setting: ADFORGE_AZURE_<name> when set, else its old name if it had one, else
    empty."""
    return environ.get(f"ADFORGE_AZURE_{name}") or environ.get(_OLD_AZURE_NAMES.get(name, ""), "")


def openai_account(environ: Mapping[str, str]) -> tuple[str, str]:
    """The key and address for OpenAI's models. Our Azure copy of them, which serves the same
    model names, wins when both its key and its address are set. An empty address means
    OpenAI's own servers."""
    azure_key = azure_setting(environ, "OPENAI_KEY")
    azure_address = azure_setting(environ, "OPENAI_BASE_URL")
    if azure_key and azure_address:
        return azure_key, azure_address
    return environ.get("OPENAI_API_KEY", ""), environ.get("OPENAI_BASE_URL", "")


def openai_pictures_per_minute(environ: Mapping[str, str]) -> int:
    """How many pictures this machine asks OpenAI for a minute. Anything below 1 stops the app
    at startup, before a deploy replaces the running one, instead of failing every picture."""
    rate = int(environ.get("OPENAI_PICTURES_PER_MINUTE") or 220)
    if rate < 1:
        raise ValueError(f"OPENAI_PICTURES_PER_MINUTE must be 1 or more, not {rate}.")
    return rate


def azure_pictures_per_minute(environ: Mapping[str, str]) -> int:
    """How many pictures this machine asks each Azure picture model for a minute. Below 1 it
    stops the app at startup, as openai_pictures_per_minute does."""
    rate = int(azure_setting(environ, "PICTURES_PER_MINUTE") or 8)
    if rate < 1:
        raise ValueError(f"ADFORGE_AZURE_PICTURES_PER_MINUTE must be 1 or more, not {rate}.")
    return rate


def openai_pictures_account(environ: Mapping[str, str]) -> tuple[str, str]:
    """The key and address of OpenAI's own servers, which draw the pictures our Azure models
    can't (ADR 0071). An empty key fails each picture that gets there, saying so."""
    return environ.get("OPENAI_API_KEY", ""), environ.get("OPENAI_BASE_URL", "")


def azure_pictures_account(environ: Mapping[str, str]) -> tuple[str, str]:
    """The key and address of our Azure picture models, which every picture is tried on
    first (ADR 0071). Empty unless both are set: then every picture goes to OpenAI."""
    azure_key = azure_setting(environ, "OPENAI_KEY")
    azure_address = azure_setting(environ, "OPENAI_BASE_URL")
    if azure_key and azure_address:
        return azure_key, azure_address
    return "", ""


def second_azure_account(environ: Mapping[str, str]) -> tuple[str, str, frozenset[str]]:
    """The key, address and models of a second Azure account, for models our main Azure
    account's region doesn't offer (Julian 2026-11-25: gpt-6.2-sol can't be deployed in East
    US 2). Its models are named comma-separated; each is deployed there under its own name.
    Empty unless all three are set: then every model stays on the main account."""
    key = azure_setting(environ, "SECOND_KEY")
    address = azure_setting(environ, "SECOND_BASE_URL")
    models = frozenset(
        name.strip() for name in azure_setting(environ, "SECOND_MODELS").split(",") if name.strip()
    )
    if key and address and models:
        return key, address, models
    return "", "", frozenset()


# Tests point the addresses at a local stand-in.
CLAUDE_API_KEY = os.environ.get("CLAUDE_API_KEY", "")
CLAUDE_API_BASE_URL = "https://api.anthropic.com"
# Set, the Producer runs on Claude in Amazon Bedrock instead of the Anthropic API.
CLAUDE_BEDROCK_API_KEY = os.environ.get("CLAUDE_BEDROCK_API_KEY", "")
CLAUDE_BEDROCK_REGION = os.environ.get("CLAUDE_BEDROCK_REGION", "us-east-1")
# The Bedrock doors a Claude call tries in order when one is overloaded: "regional" is
# bedrock-mantle in CLAUDE_BEDROCK_REGION, "global" is bedrock-runtime with the global
# profile (Amazon picks a region with room). "regional" alone = no global door.
CLAUDE_BEDROCK_DOORS = os.environ.get("CLAUDE_BEDROCK_DOORS", "regional,global")
# With both keys set, a user's chat whose Claude call every Bedrock door is too busy for
# (overloaded) goes to the direct API until its work is done. 0 keeps every call on Bedrock.
CLAUDE_FALLBACK_TO_DIRECT = os.environ.get("CLAUDE_FALLBACK_TO_DIRECT", "1").strip() != "0"
# A staff chat's Claude turn that Bedrock is still overloaded for after the quick tries asks
# again with growing waits (10, 20, 40, then 60 s) for up to this many seconds before it stops:
# Bedrock's overloads come in bursts of 3 to 7 minutes (Julian, Dec 16). 0 turns it off.
CLAUDE_OVERLOAD_WAIT_SECONDS = float(os.environ.get("CLAUDE_OVERLOAD_WAIT_SECONDS", "480"))
OPENAI_API_KEY, OPENAI_BASE_URL = openai_account(os.environ)
OPENAI_PICTURES_KEY, OPENAI_PICTURES_BASE_URL = openai_pictures_account(os.environ)
AZURE_PICTURES_KEY, AZURE_PICTURES_BASE_URL = azure_pictures_account(os.environ)
# Text uses that same Azure account only when both settings are present. Keep the route
# explicit: local test servers and optional OpenAI base URLs aren't Azure deployments.
OPENAI_TEXT_ON_AZURE = bool(AZURE_PICTURES_KEY and AZURE_PICTURES_BASE_URL)
# A GPT Producer can keep working on OpenAI's own API after three failed Azure attempts.
OPENAI_FALLBACK_TO_DIRECT = os.environ.get("OPENAI_FALLBACK_TO_DIRECT", "1").strip() != "0"
AZURE_SECOND_KEY, AZURE_SECOND_BASE_URL, AZURE_SECOND_MODELS = second_azure_account(os.environ)
# The name of gpt-image-2.5-sunburst's deployment on Azure. Empty means it has the model's own
# name, as Azure's copies of the other models do.
AZURE_PICTURES_DEPLOYMENT = azure_setting(os.environ, "PICTURES_DEPLOYMENT")
# Azure allows 10 pictures a minute on each of its two picture models (Dec 30 2026,
# docs/rate-limits.md). As with OpenAI's below, the live machine takes 8 and the test box 2.
AZURE_PICTURES_PER_MINUTE = azure_pictures_per_minute(os.environ)
# How long an Azure picture model that was down or out of credits is sent nothing.
AZURE_PICTURES_REST_SECONDS = 30.0
# The same for one that never answered: a picture waits two minutes to learn that.
AZURE_PICTURES_REST_AFTER_TIMEOUT_SECONDS = 300.0
# How much of its reasoning an agent's model is asked to summarise on each turn, kept on the
# turn's record and its trace (spec #247 point 16): "auto", "concise" or "detailed". Empty
# asks for none, for a deployment that refuses it.
OPENAI_REASONING_SUMMARY = os.environ.get("OPENAI_REASONING_SUMMARY", "auto")
ADFORGE_RAW_ARGUMENTS_LOG = os.environ.get("ADFORGE_RAW_ARGUMENTS_LOG", "")

# Firecrawl reads product pages in a real browser. Empty means the page is read with a plain
# download instead, and the user is told so.
FIRECRAWL_API_KEY = os.environ.get("FIRECRAWL_API_KEY", "")
# Tests point it at a local stand-in.
FIRECRAWL_URL = os.environ.get("FIRECRAWL_URL", "https://api.firecrawl.dev")

# A product page's YouTube download fallback. Empty leaves the player as its link.
APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "")

# Tests point it at a local stand-in.

# Instantly (spec #2012): where outreach emails to shops go out from and their replies come
# back. Unset, AdForge reads and sends nothing there.
INSTANTLY_API_KEY = os.environ.get("INSTANTLY_API_KEY", "").strip()
# Tests point it at a local stand-in.
INSTANTLY_URL = os.environ.get("INSTANTLY_URL", "https://api.instantly.ai")
# Gmail accounts that send outreach emails are connected on staff's Connections page, each with
# an app password. Tests point these at a local stand-in (imap:// and smtp://, unencrypted).
GMAIL_IMAP_URL = os.environ.get("GMAIL_IMAP_URL", "imaps://imap.gmail.com:993")
GMAIL_SMTP_URL = os.environ.get("GMAIL_SMTP_URL", "smtps://smtp.gmail.com:465")

ELEVENLABS_API_KEY = os.environ.get("ELEVENLABS_API_KEY", "")
# Tests point it at a local stand-in.
ELEVENLABS_BASE_URL = os.environ.get("ELEVENLABS_BASE_URL", "https://api.elevenlabs.io")

FAL_KEY = os.environ.get("FAL_KEY", "")
# Tests point it at a local stand-in.
FAL_BASE_URL = os.environ.get("FAL_BASE_URL", "https://fal.run")
# fal's queue, for clips: asked for, then waited for. Tests point it at a local stand-in.
FAL_QUEUE_URL = os.environ.get("FAL_QUEUE_URL", "https://queue.fal.run")
# fal's storage, where a B-roll clip's pictures are put for Creatify to fetch. Tests point it
# at a local stand-in.
FAL_STORAGE_URL = os.environ.get("FAL_STORAGE_URL", "https://rest.fal.ai")
# fal answers once the music is made, which takes longer the longer the music.
FAL_TIMEOUT_SECONDS = 300.0

# A customer's head redrawn from a cast portrait through a mask.
REPLICATE_API_TOKEN = os.environ.get("REPLICATE_API_TOKEN", "")
REPLICATE_BASE_URL = os.environ.get("REPLICATE_BASE_URL", "https://api.replicate.com/v1")
REPLICATE_TIMEOUT_SECONDS = float(os.environ.get("REPLICATE_TIMEOUT_SECONDS", "120"))

CREATIFY_API_ID = os.environ.get("CREATIFY_API_ID", "")
CREATIFY_API_KEY = os.environ.get("CREATIFY_API_KEY", "")
# Where B-roll clips are made, by Boreal-H3. Tests point it at a local stand-in.
CREATIFY_BASE_URL = os.environ.get("CREATIFY_BASE_URL", "https://api.creatify.ai")
# How long to wait for Creatify to answer one request.
CREATIFY_TIMEOUT_SECONDS = 120.0
# How many pieces of page videos one B-roll clip is sent at most, as Video 1, 2, 3. One is
# the normal case; more is proposed only (spec #210 audit item 7, not approved yet).
BROLL_MOST_PIECES = 1

# Paid scene runs available for the same asked change in one session.
ASKED_CHANGE_TRY_LIMIT = int(os.environ.get("ASKED_CHANGE_TRY_LIMIT", "3"))

# Owner uploads are watched for up to three minutes. Longer page videos are sampled at
# one still a second and watched for up to 20 minutes (#1841).
WATCH_VIDEO_MOST_SECONDS = 180
WATCH_PAGE_VIDEO_MOST_SECONDS = 1_200
LONG_VIDEO_STILLS_PER_SECOND = 1
WATCH_VIDEO_CONCURRENCY = 2
# The planner sees the library on sheets of this many pictures across and down, each numbered
# and labelled under it (#210 point 9): 2 puts 4 on a sheet, so its 50 pictures hold 200.
LIBRARY_SHEET_ACROSS = 2

# Langfuse, where every agent turn, tool call and model call is sent to be looked at as a
# tree. Tracing is off unless both keys are set.
LANGFUSE_PUBLIC_KEY = os.environ.get("LANGFUSE_PUBLIC_KEY", "")
LANGFUSE_SECRET_KEY = os.environ.get("LANGFUSE_SECRET_KEY", "")
LANGFUSE_BASE_URL = os.environ.get("LANGFUSE_BASE_URL", "https://cloud.langfuse.com")
# Which machine's traces they are, so Langfuse keeps each box's apart, such as "azure" on the
# Azure box: lowercase letters, digits, "-" and "_", not starting with "langfuse".
LANGFUSE_ENVIRONMENT = os.environ.get("LANGFUSE_ENVIRONMENT", "development")

# Which machine and code made each finished video (spec #1974), kept on it for staff: the
# machine's name (falls back to Langfuse's), and the commit and branch deploy/deploy.sh built.
# A local run without them keeps blanks.
MACHINE_NAME = os.environ.get("MACHINE_NAME", "") or LANGFUSE_ENVIRONMENT
GIT_COMMIT = os.environ.get("GIT_COMMIT", "")
GIT_BRANCH = os.environ.get("GIT_BRANCH", "")

# Sentry, where every failure and fallback is sent, grouped by kind, for the developer to look
# at and be emailed about (adforge/monitoring.py). Off unless the DSN is set; never set in tests.
# Its environment is Langfuse's, so each machine's failures are kept apart the same way.
# A test run never sends, even inside a container whose .env sets the DSN.
SENTRY_DSN = "" if "pytest" in sys.modules else os.environ.get("SENTRY_DSN", "")

# How often to ask whether a clip is made yet. One usually takes under a minute, but it is
# paid for, so it is waited for however long it takes: past this, the shop owner is told
# it's still being made.
CLIP_POLL_SECONDS = 10.0
CLIP_SLOW_AFTER_SECONDS = 600.0

# ffmpeg must be a build that can draw text and subtitles (drawtext, subtitles). Homebrew's
# plain ffmpeg can't, so on a Mac its ffmpeg-full is used where it's installed.
_FFMPEG_FULL = Path("/opt/homebrew/opt/ffmpeg-full/bin")
_FFMPEG_DIR = f"{_FFMPEG_FULL}/" if _FFMPEG_FULL.is_dir() else ""
FFMPEG = os.environ.get("FFMPEG", f"{_FFMPEG_DIR}ffmpeg")
FFPROBE = os.environ.get("FFPROBE", f"{_FFMPEG_DIR}ffprobe")

# Links and photo links that lead to this machine or a private network are never fetched,
# so a pasted link can't make the server reach places only it can see. Tests turn this on
# to fetch from their local test shop.
FETCH_PRIVATE_ADDRESSES = False

# Seconds to wait before each retry when an outside service is down, busy (429) or errors,
# unless it says how long (Retry-After): five tries in total, over about three and a half
# minutes, as a busy service needs (round 7: 429s from the voice service outlasted 10 s).
# Up to this share of each wait is added at random, so calls turned away together come
# back apart.
RETRY_DELAYS_SECONDS = [5.0, 20.0, 60.0, 120.0]
RETRY_JITTER_SHARE = 0.2
# The longest a service saying how long to wait (Retry-After) is waited for at a time.
LONGEST_RETRY_WAIT_SECONDS = 300.0

# The most input tokens our Azure deployment of the agents' models takes in one call, when it
# is lower than the model's own window. 0 means the model's own.
AZURE_OPENAI_MAX_INPUT_TOKENS = int(azure_setting(os.environ, "MAX_INPUT_TOKENS") or 0)

# The producer carries on by itself (spec #272): a turn the safety filter stopped is taken again
# once after each of these waits, and one that stops with the ad unfinished and nothing
# waiting is nudged to carry on at most this many times per message from the shop owner.
PRODUCER_FILTER_RETRY_SECONDS = [30.0, 120.0]
PRODUCER_MOST_NUDGES = 2

# Last, once every setting is read: the web server and each Celery worker start Sentry here.
from adforge import monitoring  # noqa: E402

monitoring.start(SENTRY_DSN, LANGFUSE_ENVIRONMENT)

# Shared outside-service admission (all workers and ads use the same Postgres state).
# OpenAI's own limit is 250 pictures a minute (Dec 22 2026, docs/rate-limits.md).
# Each machine paces only itself, so the live one takes 220 and the test box, which shares
# the account, is set to the other 30 in its deploy/.env.
OPENAI_PICTURES_PER_MINUTE = openai_pictures_per_minute(os.environ)
FIRECRAWL_REQUESTS_PER_MINUTE = 10
FIRECRAWL_CONCURRENCY = 2
ELEVENLABS_TRANSCRIPTION_CONCURRENCY = 8
SERVICE_LIMIT_NOTICE_SECONDS = 120.0
