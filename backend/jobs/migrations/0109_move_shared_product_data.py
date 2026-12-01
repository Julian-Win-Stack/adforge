from copy import deepcopy
from itertools import groupby

from django.db import migrations

SHARED = (
    "product_url",
    "page_text",
    "page_reviews",
    "selling_facts",
    "photo_worry",
    "page_text_full",
    "page_final_url",
    "page_canonical_url",
    "page_html_key",
    "firecrawl",
    "product_options",
    "colours",
    "side_photos",
    "real_size",
    "real_size_estimated",
    "product_behaviour",
    "brand",
    "product_name",
)

# These warnings used to live on ads even though they concerned the whole product.
PRODUCT_NOTICES = frozenset(
    """
    page_unreadable no_product_photo paste_refused paste_kept paste_wants_photos panel_closed
    copy_refused copy_kept_old_ids side_picker_failed page_photos_not_kept photo_picker
    tiny_page_photo photo_not_measured page_text_not_copied page_reviews_capped paste_not_checked page_video
    youtube_not_downloaded
    no_firecrawl firecrawl_failed saved_page_missing page_read_again photo_not_labelled
    labelled_for_the_picker labelled_from_file picker_label_kept product_video_transcript_failed
""".split()
)

PHOTOS = "photos"
VIDEOS = "videos"
LIBRARY = "library"
MEDIA = {
    PHOTOS: ("ProductPhoto", "position"),
    VIDEOS: ("ProductVideo", "position"),
    LIBRARY: ("LibraryItem", "number"),
}

SCENE_REFS = {
    "packaging_photo": LIBRARY,
    "needs.*.photos.*": LIBRARY,
    "scene_pictures.*.number": LIBRARY,
    "excluded.*": LIBRARY,
    "piece.video": VIDEOS,
    "silent.photo": LIBRARY,
}
SENT_REFS = {
    **{
        f"{field}.*.library_number": LIBRARY
        for field in (
            "photos",
            "pictures",
            "picture_photos",
            "left_out",
            "strangers_left_out",
        )
    },
    "pieces.*.video": VIDEOS,
    "recolours.*.of": LIBRARY,
    "recolours.*.made": LIBRARY,
    "form.picks.*.item": LIBRARY,
    "form.real_photo": LIBRARY,
}
ITEM_REFS = {
    "source.photo": PHOTOS,
    "source.video": VIDEOS,
    "source.of": LIBRARY,
    "cut_out.helpers.*": LIBRARY,
}
SIDE_REFS = {
    "answer.sides.*.ranked.*.photo": LIBRARY,
    "answer.boxes.*.photo": LIBRARY,
    "answer.left_out.*.photo": LIBRARY,
}


def below(field, paths):
    return {f"{field}.{path}": kind for path, kind in paths.items()}


# Where these numbers are still read when opening, checking or changing a saved ad.
REFERENCES = (
    ("Scene", "job_id", SCENE_REFS),
    ("SceneStep", "scene__job_id", {**SCENE_REFS, "pictures_sent.*.photo": PHOTOS}),
    ("ProducedItem", "job_id", below("sent", SENT_REFS)),
    ("AgentFix", "step__scene__job_id", below("scene_before", SCENE_REFS)),
    ("SceneAgentRun", "agent_fix__step__scene__job_id", below("scene_before", SCENE_REFS)),
    (
        "AgentFixTry",
        "agent_fix__step__scene__job_id",
        {
            **below("scene_row", SCENE_REFS),
            **below("sent", SENT_REFS),
        },
    ),
)


def _replace(value, path, shift):
    if not path:
        return shift(value) if type(value) is int else value
    head, *tail = path
    if head == "*" and isinstance(value, list):
        return [_replace(each, tail, shift) for each in value]
    if isinstance(value, dict) and head in value:
        return {**value, head: _replace(value[head], tail, shift)}
    return value


def _numbers(record, paths, shift):
    for path, kind in paths.items():
        record = _replace(record, path.split("."), lambda number: shift(kind, number))
    return record


def _record_fields(record, paths):
    return {
        field: getattr(record, field)
        for field in {path.split(".", 1)[0] for path in paths}
        if hasattr(record, field)
    }


def _update(record, fields):
    changed = {name: value for name, value in fields.items() if getattr(record, name) != value}
    for name, value in changed.items():
        setattr(record, name, value)
    if changed:
        record.save(update_fields=changed.keys())


def _job_records(tables, job):
    for model, key, refs in REFERENCES:
        table = tables[model]
        needed = {path.split(".", 1)[0] for path in refs}
        if model == "SceneStep":
            needed.add("photo_id")
        fields = [
            field.attname for field in table.model._meta.concrete_fields if field.attname in needed
        ]
        for row in table.filter(**{key: job.pk}).only(*fields).iterator():
            yield row, refs


def _tables(apps, database):
    names = {name for name, _ in MEDIA.values()} | {model for model, _, _ in REFERENCES}
    return {
        name: apps.get_model("jobs", name)._base_manager.using(database)
        for name in names | {"Job", "Product"}
    }


def _shifter(numbers):
    return lambda kind, number: numbers[kind].get(number, number)


def move_to_product(apps, schema_editor):
    tables = _tables(apps, schema_editor.connection.alias)

    def keep(group):
        first = group[0]
        product = tables["Product"].create(
            session_id=first.session_id, **{name: getattr(first, name) for name in SHARED}
        )
        warnings = []
        legacy = {}
        last = dict.fromkeys(MEDIA, 0)
        for number, job in enumerate(group, 1):
            media = {
                kind: list(tables[model].filter(job_id=job.pk).order_by(f"-{field}"))
                for kind, (model, field) in MEDIA.items()
            }
            numbers = {
                kind: {getattr(row, field): getattr(row, field) + last[kind] for row in media[kind]}
                for kind, (_, field) in MEDIA.items()
            }
            shift = _shifter(numbers)
            shared_warnings = [each for each in job.warnings if each.get("kind") in PRODUCT_NOTICES]
            warnings.extend(shared_warnings)
            if len(group) > 1:
                # Ad numbers and media numbers are also stable when copying a session.
                legacy[str(number)] = {
                    "page": {name: getattr(job, name) for name in SHARED},
                    "numbers": numbers,
                    "warnings": shared_warnings,
                }
            _update(
                job,
                {
                    "product_id": product.pk,
                    "number": number,
                    "ad_warnings": [
                        each for each in job.warnings if each.get("kind") not in PRODUCT_NOTICES
                    ],
                    "colour_photo_positions": sorted(
                        shift(PHOTOS, row.position)
                        for row in media[PHOTOS]
                        if row.shows_product_colour
                    ),
                    "product_photos": [shift(LIBRARY, each) for each in job.product_photos],
                },
            )
            if any(old != new for choices in numbers.values() for old, new in choices.items()):
                for row, refs in _job_records(tables, job):
                    _update(row, _numbers(_record_fields(row, refs), refs, shift))
            for kind, (_, field) in MEDIA.items():
                for row in media[kind]:
                    # Highest first to keep the old per-ad uniqueness during the shift.
                    changes = {field: shift(kind, getattr(row, field)), "product_id": product.pk}
                    if kind == LIBRARY:
                        changes.update(_numbers(_record_fields(row, ITEM_REFS), ITEM_REFS, shift))
                    _update(row, changes)
                last[kind] = max(numbers[kind].values(), default=last[kind])
        _update(product, {"warnings": warnings, "legacy_job_inputs": legacy})

    ordered = tables["Job"].order_by("session_id", "created_at", "pk")
    for session_id, group in groupby(ordered.iterator(), key=lambda job: job.session_id):
        if session_id is None:
            for job in group:
                keep([job])
        else:
            keep(list(group))


def _ad_media(tables, job, owned, media, photo_numbers, video_numbers, extra, side_photos):
    selected = {kind: set(owned[kind]) | extra[kind] for kind in MEDIA}

    def keep(kind, number):
        if number in media[kind]:
            selected[kind].add(number)
        return number

    for number in job.product_photos:
        keep(LIBRARY, number)
    for number in job.colour_photo_positions:
        keep(PHOTOS, number)
    _numbers(side_photos, SIDE_REFS, keep)
    for row, refs in _job_records(tables, job):
        _numbers(_record_fields(row, refs), refs, keep)
        if row._meta.model_name == "scenestep" and row.photo_id in photo_numbers:
            keep(PHOTOS, photo_numbers[row.photo_id])
    # Include source pictures of derived library entries and the videos photos refer to.
    seen = set()
    while pending := selected[LIBRARY] - seen:
        for number in pending:
            _numbers(_record_fields(media[LIBRARY][number], ITEM_REFS), ITEM_REFS, keep)
        seen.update(pending)
    for number in selected[PHOTOS]:
        source = media[PHOTOS][number].from_video_id
        if source in video_numbers:
            keep(VIDEOS, video_numbers[source])
    for kind, choices in selected.items():
        assigned = owned[kind]
        used = set(assigned.values())
        last = max([*used, *media[kind]], default=0)
        for number in sorted(choices - assigned.keys()):
            if number in used:
                last += 1
                assigned[number] = last
            else:
                assigned[number] = number
            used.add(assigned[number])
    return owned


def restore_to_jobs(apps, schema_editor):
    tables = _tables(apps, schema_editor.connection.alias)
    for product in tables["Product"].iterator():
        jobs = list(tables["Job"].filter(product_id=product.pk).order_by("number"))
        media = {
            kind: {getattr(row, field): row for row in tables[model].filter(product_id=product.pk)}
            for kind, (model, field) in MEDIA.items()
        }
        if not jobs and any(media.values()):
            # Old media needs a Job owner even if the last ad was removed after the upgrade.
            jobs = [tables["Job"].create(session_id=product.session_id, product_id=product.pk)]
        if not jobs:
            continue
        legacy = product.legacy_job_inputs
        raw = {name: getattr(product, name) for name in SHARED}
        owners = {kind: {} for kind in MEDIA}
        remaining_warnings = list(product.warnings)
        for number, kept in legacy.items():
            for kind, numbers in kept["numbers"].items():
                owners[kind].update({shared: int(number) for shared in numbers.values()})
            for warning in kept["warnings"]:
                if warning in remaining_warnings:
                    remaining_warnings.remove(warning)
        photo_numbers = {row.pk: number for number, row in media[PHOTOS].items()}
        video_numbers = {row.pk: number for number, row in media[VIDEOS].items()}
        first_number = jobs[0].number
        live_numbers = {job.number for job in jobs}
        for job in jobs:
            kept = legacy.get(str(job.number))
            owned = {
                kind: {
                    shared: int(old)
                    for old, shared in kept["numbers"][kind].items()
                    if shared in media[kind]
                }
                if kept
                else {}
                for kind in MEDIA
            }
            extra = {
                kind: {
                    number
                    for number in media[kind]
                    if not kept
                    or job.number == first_number
                    and owners[kind].get(number) not in live_numbers
                }
                for kind in MEDIA
            }
            from_product = not kept or job.number == 1
            numbers = _ad_media(
                tables,
                job,
                owned,
                media,
                photo_numbers,
                video_numbers,
                extra,
                raw["side_photos"] if from_product else None,
            )
            shift = _shifter(numbers)
            copied = {kind: {} for kind in MEDIA}
            for kind in (VIDEOS, PHOTOS, LIBRARY):
                model, field = MEDIA[kind]
                for number, local in numbers[kind].items():
                    row = media[kind][number]
                    new = {"job_id": job.pk, field: local}
                    if kind == PHOTOS:
                        new["shows_product_colour"] = number in job.colour_photo_positions
                        new["from_video_id"] = copied[VIDEOS].get(
                            row.from_video_id, row.from_video_id
                        )
                    if kind == LIBRARY:
                        new.update(_numbers(_record_fields(row, ITEM_REFS), ITEM_REFS, shift))
                    owner = owners[kind].get(number)
                    if owner == job.number or (
                        owner not in live_numbers and job.number == first_number
                    ):
                        tables[model].filter(pk=row.pk).update(**new)
                        copied[kind][row.pk] = row.pk
                    else:
                        fields = {
                            field.attname: getattr(row, field.attname)
                            for field in row._meta.concrete_fields
                            if not field.primary_key
                        }
                        made = tables[model].create(**{**fields, **new})
                        copied[kind][row.pk] = made.pk
                        if "created_at" in fields:
                            tables[model].filter(pk=made.pk).update(created_at=fields["created_at"])
            for row, refs in _job_records(tables, job):
                updates = _numbers(_record_fields(row, refs), refs, shift)
                if row._meta.model_name == "scenestep" and row.photo_id in copied[PHOTOS]:
                    updates["photo_id"] = copied[PHOTOS][row.photo_id]
                _update(row, updates)
            # Variants regain their own page. The base ad keeps edits to the shared page.
            page = deepcopy(raw if from_product else kept["page"])
            if from_product:
                page["side_photos"] = _numbers(page["side_photos"], SIDE_REFS, shift)
            shared_warnings = kept["warnings"] if kept else product.warnings
            if kept and job.number == first_number:
                shared_warnings = [*shared_warnings, *remaining_warnings]
            _update(
                job,
                {
                    **page,
                    "product_photos": [shift(LIBRARY, number) for number in job.product_photos],
                    "warnings": sorted(
                        [*shared_warnings, *job.ad_warnings], key=lambda w: w.get("at", "")
                    ),
                },
            )


class Migration(migrations.Migration):
    dependencies = [("jobs", "0108_share_session_product")]
    operations = [migrations.RunPython(move_to_product, restore_to_jobs)]
