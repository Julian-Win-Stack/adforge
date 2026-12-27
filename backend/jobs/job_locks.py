"""Locks that make one job's work of one kind run one at a time, across workers."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection

from .models import Job

# The product's library: what is checked, labelled and added to it (jobs.library_items).
LIBRARY_LOCK = 5
# The product-only versions of the library's photos: which are made (jobs.library_items).
PRODUCT_ONLY_LOCK = 6
# One library picture recoloured one colour (jobs.recolour): made, checked and added once.
RECOLOUR_LOCK = 7
# An owner part's picture (jobs.owner_parts): drawn, labelled and kept once per job at a time.
PART_PICTURE_LOCK = 8
# One library photo's stranger's face changed to the presenter's (jobs.face_swap): made,
# checked and added once per portrait.
FACE_SWAP_LOCK = 9
# The side picker's one call per product (jobs.side_photos): asked and kept once.
SIDE_PHOTOS_LOCK = 10
# The page's Product card, including the fallback when a scene needs it.
PRODUCT_CARD_LOCK = 11
PAGE_VIDEO_WATCH_LOCK = 12
VIDEO_SAVE_LOCK = 13
# A reference ad's breakdown is paid for and kept once for its session and file.
REFERENCE_AD_LOCK = 14
FIRST_REPLY_LOCK = 15
# An Anthropic upload, shared by all chats that show the stored picture.
CLAUDE_FILE_LOCK = 16
# A product's look line (jobs.product_look): written once, by one writer at a time.
PRODUCT_LOOK_LOCK = 17
# The shared size read runs after the look line is ready, one per product at a time.
PRODUCT_SIZE_LOCK = 35
# A tiny product's enlarged guides (jobs.product_guides): made once per product's photos.
PRODUCT_GUIDES_LOCK = 19
# A saved GPT compaction is rebuilt on the other service at most once at a time.
GPT_COMPACTION_LOCK = 20
# A page's graphic cuts, shared by all its ads.
GRAPHIC_CUTS_LOCK = 21
# One caption erase and recheck for a library frame shared by multiple ads.
ERASE_FRAME_WORDS_LOCK = 24
# A paste pose question for the same job, shop photo and scene words.
POSE_FIT_LOCK = 1893
# One words look for the library photos shared by a product's ads.
LOOK_AT_PHOTO_WORDS_LOCK = 25
POLISH_MEASURE_LOCK = 26
# One product picture's edge check (jobs.product_edges): asked once, shared by its ads.
PRODUCT_EDGES_LOCK = 27
# One reference-photo pick for a drawn product's wrong part and the owner's attachments.
PART_PHOTO_PICK_LOCK = 28
# The answer about who appears in a library photo shared by several ads.
PHOTO_PERSON_LOCK = 29
# One side check for a shot's exact photo and words, shared by planning and drawing.
SHOT_SIDE_CHECK_LOCK = 31
# One owner repair may prepare and save a picture for a scene at a time.
OWNER_PART_REPAIR_LOCK = 34
# One source-photo question for exactly these images and words, shared by a product's ads.
SHOT_PHOTO_QUESTION_LOCK = 1936
# A finished ad video's preview copy (jobs.preview_copy): made once per clean file.
PREVIEW_COPY_LOCK = 2086


@contextmanager
def one_job_at_a_time(lock: int, job: Job) -> Iterator[None]:
    """Wait for, then hold while the block runs, the Postgres advisory lock `lock` for `job`,
    so work done under it for the same job runs one at a time. It is held by the database
    connection, not a transaction, so what is done under it is kept as it happens."""
    with one_at_a_time(lock, str(job.pk)):
        yield


@contextmanager
def one_at_a_time(lock: int, key: str) -> Iterator[None]:
    """one_job_at_a_time for work keyed by `key`, such as one job's one picture, rather than
    the whole job."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", [lock, key])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", [lock, key])


def in_use(lock: int, key: str) -> bool:
    """Whether anyone, in any process, holds the keyed lock or waits for it. It only looks, so
    it never makes someone's `try_one_at_a_time` fail."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND objsubid = 2"
            " AND classid = %s::oid AND objid = hashtext(%s)::oid AND database ="
            " (SELECT oid FROM pg_database WHERE datname = current_database()))",
            [lock, key],
        )
        return bool(cursor.fetchone()[0])


@contextmanager
def try_one_at_a_time(lock: int, key: str) -> Iterator[bool]:
    """Try the same keyed lock without making another worker wait behind its holder."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, hashtext(%s))", [lock, key])
        acquired = bool(cursor.fetchone()[0])
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", [lock, key])
