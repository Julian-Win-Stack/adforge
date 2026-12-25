"""What serves the app loads all its page code before the first request (adforge/wsgi.py)."""

import subprocess
import sys
from pathlib import Path


def test_the_page_code_is_loaded_before_the_first_request() -> None:
    """Otherwise the first visitor of each new backend's worker waits 4 to 5 s for it."""
    code = "import sys, adforge.wsgi; sys.exit('chat.api' not in sys.modules)"
    ran = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], timeout=60)

    assert ran.returncode == 0
