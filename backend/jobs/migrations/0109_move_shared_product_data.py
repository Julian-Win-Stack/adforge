from itertools import groupby

from django.db import migrations

SHARED = (
    "product_url",
    "page_text",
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

# The product-wide notice kinds when the Product record was introduced.
PRODUCT_NOTICES = frozenset(
    """
    page_unreadable no_product_photo paste_refused paste_kept paste_wants_photos panel_closed
    copy_refused copy_kept_old_ids side_picker_failed page_photos_not_kept photo_picker
    tiny_page_photo page_text_not_copied paste_not_checked page_video youtube_not_downloaded
    no_firecrawl firecrawl_failed saved_page_missing page_read_again photo_not_labelled
    labelled_for_the_picker labelled_from_file picker_label_kept
""".split()
)


def _move_assets(rows, product, number_field, offset, *, source_offsets=None):
    # Positive shifts go highest first so the legacy per-job uniqueness still holds.
    highest = offset
    for row in rows.order_by(f"-{number_field}").iterator():
        number = getattr(row, number_field) + offset
        setattr(row, number_field, number)
        row.product_id = product.pk
        fields = ["product", number_field]
        if source_offsets is not None:
            for key, shift in source_offsets.items():
                if key in row.source:
                    row.source[key] += shift
            fields.append("source")
            if row.cut_out and "helpers" in row.cut_out:
                row.cut_out["helpers"] = [number + offset for number in row.cut_out["helpers"]]
                fields.append("cut_out")
        row.save(update_fields=fields)
        highest = max(number, highest)
    return highest


def _move_scene_references(scene, video_offset, library_offset):
    changed = []
    if video_offset and scene.piece and "video" in scene.piece:
        scene.piece["video"] += video_offset
        changed.append("piece")
    if library_offset:
        packaging_photo = getattr(scene, "packaging_photo", None)
        if packaging_photo is not None:
            scene.packaging_photo = packaging_photo + library_offset
            changed.append("packaging_photo")
        for need in scene.needs:
            if "photos" in need:
                need["photos"] = [number + library_offset for number in need["photos"]]
        for picture in scene.scene_pictures:
            if "number" in picture:
                picture["number"] += library_offset
        scene.excluded = [number + library_offset for number in scene.excluded]
        changed.extend(["needs", "scene_pictures", "excluded"])
        silent = getattr(scene, "silent", None)
        if silent and "photo" in silent:
            silent["photo"] += library_offset
            changed.append("silent")
    if changed:
        scene.save(update_fields=changed)


def move_to_product(apps, schema_editor):
    database = schema_editor.connection.alias
    products = apps.get_model("jobs", "Product").objects.using(database)
    jobs = apps.get_model("jobs", "Job").objects.using(database)
    photos = apps.get_model("jobs", "ProductPhoto").objects.using(database)
    videos = apps.get_model("jobs", "ProductVideo").objects.using(database)
    library = apps.get_model("jobs", "LibraryItem").objects.using(database)
    scenes = apps.get_model("jobs", "Scene").objects.using(database)
    steps = apps.get_model("jobs", "SceneStep").objects.using(database)

    def keep(group):
        # Keep the page and the numbers seen by the most recent ad that kept a page.
        primary = next((job for job in reversed(group) if job.page_html_key), group[-1])
        product = products.create(
            session_id=primary.session_id,
            **{name: getattr(primary, name) for name in SHARED},
        )
        product.warnings = [
            warning
            for job in group
            for warning in job.warnings
            if warning.get("kind") in PRODUCT_NOTICES
        ]
        product.save(update_fields=["warnings"])
        numbers = {job.pk: number for number, job in enumerate(group, 1)}
        photo_offset = video_offset = library_offset = 0
        for job in [primary, *(other for other in group if other.pk != primary.pk)]:
            own_photos = photos.filter(job_id=job.pk)
            job.product_id = product.pk
            job.number = numbers[job.pk]
            job.ad_warnings = [
                warning for warning in job.warnings if warning.get("kind") not in PRODUCT_NOTICES
            ]
            job.colour_photo_positions = [
                number + photo_offset
                for number in own_photos.filter(shows_product_colour=True).values_list(
                    "position", flat=True
                )
            ]
            job.product_photos = [number + library_offset for number in job.product_photos]
            job.save(
                update_fields=[
                    "product",
                    "number",
                    "ad_warnings",
                    "colour_photo_positions",
                    "product_photos",
                ]
            )
            # Old jobs with data of their own (for example hand-created variants) keep their
            # assets as well. Their separate numbered lists can overlap the primary ad's.
            if video_offset or library_offset:
                for row in scenes.filter(job_id=job.pk).iterator():
                    _move_scene_references(row, video_offset, library_offset)
                for row in steps.filter(scene__job_id=job.pk).iterator():
                    _move_scene_references(row, video_offset, library_offset)
            last_video = _move_assets(
                videos.filter(job_id=job.pk), product, "position", video_offset
            )
            last_photo = _move_assets(own_photos, product, "position", photo_offset)
            last_item = _move_assets(
                library.filter(job_id=job.pk),
                product,
                "number",
                library_offset,
                source_offsets={"photo": photo_offset, "video": video_offset, "of": library_offset},
            )
            photo_offset, video_offset, library_offset = last_photo, last_video, last_item

    ordered = jobs.order_by("session_id", "created_at", "pk")
    for session_id, group in groupby(ordered.iterator(), key=lambda job: job.session_id):
        if session_id is None:
            for job in group:
                keep([job])
        else:
            keep(list(group))


def restore_to_jobs(apps, schema_editor):
    """A rollback gives each ad the shared data and the numbers it has since been using."""
    database = schema_editor.connection.alias
    products = apps.get_model("jobs", "Product").objects.using(database)
    jobs = apps.get_model("jobs", "Job").objects.using(database)
    Photo = apps.get_model("jobs", "ProductPhoto")
    Video = apps.get_model("jobs", "ProductVideo")
    Library = apps.get_model("jobs", "LibraryItem")

    def copy_to(row, job, *, keep_id, **fields):
        if keep_id:
            row.job_id = job.pk
            for name, value in fields.items():
                setattr(row, name, value)
            row.save(update_fields=["job", *fields])
            return row.pk
        values = {
            field.attname: getattr(row, field.attname)
            for field in row._meta.fields
            if not field.primary_key
        }
        return type(row).objects.using(database).create(**{**values, "job_id": job.pk, **fields}).pk

    for product in products.iterator():
        photos = list(Photo.objects.using(database).filter(product_id=product.pk))
        videos = list(Video.objects.using(database).filter(product_id=product.pk))
        items = list(Library.objects.using(database).filter(product_id=product.pk))
        for index, job in enumerate(jobs.filter(product_id=product.pk).order_by("number")):
            for field in SHARED:
                setattr(job, field, getattr(product, field))
            job.warnings = sorted(
                [*product.warnings, *job.ad_warnings], key=lambda w: w.get("at", "")
            )
            job.save(update_fields=[*SHARED, "warnings"])
            video_ids = {row.pk: copy_to(row, job, keep_id=index == 0) for row in videos}
            for row in photos:
                copy_to(
                    row,
                    job,
                    keep_id=index == 0,
                    from_video_id=video_ids.get(row.from_video_id),
                    shows_product_colour=row.position in job.colour_photo_positions,
                )
            for row in items:
                copy_to(row, job, keep_id=index == 0)


class Migration(migrations.Migration):
    dependencies = [("jobs", "0108_share_session_product")]
    operations = [migrations.RunPython(move_to_product, restore_to_jobs)]
