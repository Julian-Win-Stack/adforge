"""Optional page work that runs after the Product's accepted page is committed."""

import io
from base64 import b64encode
from collections import Counter
from functools import partial
from itertools import batched

from bs4 import BeautifulSoup
from celery import shared_task
from django.db import transaction
from kombu.exceptions import OperationalError
from PIL import Image
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import sync_playwright

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Message

from . import notices, page, page_branding
from .models import Job, Product
from .page_source import SavedPageMissing

_MAX_LOGO_BYTES = 2_000_000
_LOGO_SIDE = 640


def queue_page_branding(job: Job, page_key: str, charset: str | None) -> None:
    """Schedule the optional read only once the accepted page can be found by the worker."""
    transaction.on_commit(partial(_dispatch_branding, str(job.pk), page_key, charset), robust=True)


def _dispatch_branding(job_id: str, page_key: str, charset: str | None) -> None:
    try:
        keep_page_branding.apply_async(args=(job_id, page_key, charset), retry=False)
    except (OperationalError, OSError) as error:
        if (job := _job_for_page(job_id, page_key)) is not None:
            _finish(job, page_key, None, [], [(notices.PAGE_BRANDING_FAILED, str(error))])


@shared_task(reject_on_worker_lost=True)
def keep_page_branding(job_id: str, page_key: str, charset: str | None) -> None:
    """Keep optional branding for the exact page queued, even when the task is redelivered."""
    job = _job_for_page(job_id, page_key)
    if job is None:
        return
    new_notices: list[tuple[notices.Kind, str]] = []
    try:
        soup = BeautifulSoup(file_store.read(page_key), "html.parser", from_encoding=charset)
    except (OSError, ValueError, RecursionError) as error:
        _finish(job, page_key, None, [], [(notices.PAGE_BRANDING_FAILED, str(error))])
        return
    try:
        colours = page_branding.colours(soup)
    except (ValueError, OverflowError, RecursionError) as error:
        new_notices.append((notices.PAGE_BRANDING_FAILED, f"Reading brand colours: {error}"))
        colours = []
    logo: bytes | None = None
    urls = page_branding.logo_urls(soup, job.product.page_final_url)
    if not urls:
        new_notices.append((notices.SHOP_LOGO_MISSING, "The accepted page shows no shop logo."))
    skipped = []
    for url in urls[:3]:
        try:
            downloaded = page.download(url, max_bytes=_MAX_LOGO_BYTES, what="shop logo")
            content = downloaded.content
            if downloaded.content_type == "image/svg+xml":
                content = _svg_picture(content)
            logo, from_pixels = _logo_picture(content)
        except (
            OSError,
            ValueError,
            BrowserError,
            Image.DecompressionBombError,
            page.PageUnreadable,
            OutsideServiceDown,
            SavedPageMissing,
        ) as error:
            skipped.append(str(error))
            continue
        colours = list(dict.fromkeys([*colours, *from_pixels]))[:3]
        break
    if skipped:
        new_notices.append((notices.PAGE_BRANDING_FAILED, "Shop logo: " + "; ".join(skipped)))
    _finish(job, page_key, logo, colours, new_notices)


def _job_for_page(job_id: str, page_key: str) -> Job | None:
    return (
        Job.objects.select_related("product", "session")
        .filter(pk=job_id, product__page_html_key=page_key, product__page_branding_pending=True)
        .first()
    )


def _finish(
    job: Job,
    page_key: str,
    logo: bytes | None,
    colours: list[str],
    warnings: list[tuple[notices.Kind, str]],
) -> None:
    with transaction.atomic():
        product = (
            Product.objects.select_for_update()
            .filter(pk=job.product_id, page_html_key=page_key, page_branding_pending=True)
            .first()
        )
        if product is None:
            return
        if logo is not None:
            try:
                product.shop_logo = file_store.save(f"products/{product.pk}/shop-logo.png", logo)
            except OSError as error:
                warnings.append((notices.PAGE_BRANDING_FAILED, f"Saving the shop logo: {error}"))
        product.brand_colours = colours
        product.page_branding_pending = False
        product.save(update_fields=["shop_logo", "brand_colours", "page_branding_pending"])
        for kind, problem in warnings:
            level = Message.Level.PROBLEM if kind.failure else Message.Level.INFO
            notices.post_notice(job, kind, problem, level)


def _svg_picture(content: bytes) -> bytes:
    """Read SVG as an offline image with no script or resource access; keep only its pixels."""
    source = b64encode(content).decode("ascii")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            tab = browser.new_page(java_script_enabled=False, offline=True)
            tab.route("**/*", lambda route: route.abort())
            tab.set_content(
                "<style>body{margin:0} img{display:block;max-width:640px;max-height:640px}</style>"
                f'<img src="data:image/svg+xml;base64,{source}">',
                timeout=5000,
            )
            return tab.locator("img").screenshot(omit_background=True, timeout=5000)
        finally:
            browser.close()


def _logo_picture(content: bytes) -> tuple[bytes, list[str]]:
    with Image.open(io.BytesIO(content)) as decoded:
        decoded.thumbnail((_LOGO_SIDE, _LOGO_SIDE), Image.Resampling.NEAREST)
        logo = decoded.convert("RGBA")
    if logo.getbbox() is None:
        raise ValueError("The logo has no visible pixels.")
    output = io.BytesIO()
    logo.save(output, "PNG")
    rgba = batched(logo.tobytes(), 4, strict=True)
    count = Counter((r, g, b) for r, g, b, a in rgba if a == 255)
    minimum = max(1, count.total() // 20)
    colours: list[tuple[int, int, int]] = []
    for rgb, pixels in count.most_common():
        if len(colours) == 3 or pixels < minimum:
            break
        if all(max(abs(a - b) for a, b in zip(rgb, other, strict=True)) >= 24 for other in colours):
            colours.append(rgb)
    return output.getvalue(), [f"#{r:02x}{g:02x}{b:02x}" for r, g, b in colours]
