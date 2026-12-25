import os

from django.core.wsgi import get_wsgi_application
from django.urls import get_resolver

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "adforge.settings")

application = get_wsgi_application()

# Load every page's code now. Django would load it for the first request each gunicorn worker
# gets (measured Dec 24 2026: 4 to 5 s), and a deploy moves the visitors to a new backend as soon
# as it answers.
get_resolver().url_patterns  # noqa: B018
# proof s8
raise RuntimeError("proof: this version cannot start")
