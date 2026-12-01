"""Keep old ads and their media usable through the Product expansion and rollback."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from agents.scene_agent.photos import evidence_photos
from jobs.models import Job, ProducedItem, SceneStep

pytestmark = pytest.mark.django_db(transaction=True)


def test_existing_variant_keeps_its_picture_and_round_trips_its_own_inputs() -> None:
    before = [("jobs", "0113_merge_photo_notes_and_session_ideas")]
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(before)
        # A sibling migration may still be applied after rolling back the Product branch.
        # Build the historical models against the schema that migration actually left.
        historical = MigrationExecutor(connection).loader
        old = historical.project_state(list(historical.applied_migrations)).apps
        session = old.get_model("chat", "Session").objects.create()
        jobs = old.get_model("jobs", "Job").objects
        photos = old.get_model("jobs", "ProductPhoto").objects
        videos = old.get_model("jobs", "ProductVideo").objects
        library = old.get_model("jobs", "LibraryItem").objects
        scenes = old.get_model("jobs", "Scene").objects
        steps = old.get_model("jobs", "SceneStep").objects
        produced = old.get_model("jobs", "ProducedItem").objects

        first = jobs.create(
            session=session,
            product_url="https://shop.example/mug",
            page_text="First page",
            page_reviews=["My tea stays warm."],
            selling_facts={"rating": "4.5/5"},
        )
        variant = jobs.create(
            session=session,
            variant_of=first,
            product_url="https://shop.example/mug?variant=2",
            page_text="Variant page",
            page_reviews=["Fits in the car."],
            selling_facts={"stock": ["In stock"]},
            firecrawl={"files": {"page": "variant-page.json"}},
            product_photos=[1],
        )
        photos.create(job=first, position=1, file="first.png")
        videos.create(job=first, position=1, kind="video", file="first.mp4")
        library.create(
            job=first, number=1, file="first.png", source={"came_from": "page_photo", "photo": 1}
        )
        video = videos.create(job=variant, position=1, kind="video", file="variant.mp4")
        pixel_note = "1024 x 1024 px, sharp"
        photo = photos.create(
            job=variant, position=1, file="variant.png", from_video=video, pixel_note=pixel_note
        )
        kept = library.create(
            job=variant,
            number=1,
            file=photo.file,
            pixel_note=pixel_note,
            source={"came_from": "look_frame", "video": 1, "second": 0.2},
        )
        scene = scenes.create(
            job=variant,
            number=1,
            line="A day with my mug.",
            piece={"video": 1, "moment": 1},
            needs=[{"what": "the handle", "photos": [1]}],
        )
        tool = old.get_model("agents", "ToolCall").objects.create(
            session=session,
            job=variant,
            agent="scene_agent",
            tool="draw_starting_picture",
            call_id="legacy",
            arguments={},
        )
        step = steps.create(
            scene=scene,
            kind="starting_picture",
            status="finished",
            tool_call=tool,
            photo=photo,
            pictures_sent=[{"image": 1, "photo": 1, "job": "its shape"}],
        )
        picture = produced.create(
            job=variant,
            scene=scene,
            step=step,
            kind="starting_picture",
            file="existing.png",
            sent={"photos": [{"file": photo.file, "line": "The handle", "library_number": 1}]},
        )
        legacy_page = (variant.product_url, variant.page_text, variant.firecrawl)

        def assert_current() -> None:
            ad = Job.objects.get(pk=variant.pk)
            assert ad.product == Job.objects.get(pk=first.pk).product
            assert (ad.number, ad.page_text) == (2, "First page")
            assert ad.product.page_reviews == first.page_reviews
            assert ad.product.selling_facts == first.selling_facts
            assert ad.product_photos == [2]
            assert ad.photos.get(pk=photo.pk).pixel_note == pixel_note
            assert ad.library.get(pk=kept.pk).pixel_note == pixel_note
            saved = ProducedItem.objects.get(pk=picture.pk)
            [evidence] = evidence_photos(saved)
            assert evidence.library_number == 2
            assert (
                ad.library.get(number=evidence.library_number).file == evidence.file == photo.file
            )
            assert ad.library.get(pk=kept.pk).source == {
                "came_from": "look_frame",
                "video": 2,
                "second": 0.2,
            }
            assert SceneStep.objects.get(pk=step.pk).photo_id == photo.pk

        MigrationExecutor(connection).migrate(latest)
        assert_current()

        MigrationExecutor(connection).migrate(before)
        restored = jobs.get(pk=variant.pk)
        assert (restored.product_url, restored.page_text, restored.firecrawl) == legacy_page
        assert restored.page_reviews == variant.page_reviews
        assert restored.selling_facts == variant.selling_facts
        assert restored.product_photos == [1]
        assert list(photos.filter(job_id=variant.pk).values_list("pk", "position")) == [
            (photo.pk, 1)
        ]
        assert list(videos.filter(job_id=variant.pk).values_list("pk", "position")) == [
            (video.pk, 1)
        ]
        assert list(library.filter(job_id=variant.pk).values_list("pk", "number")) == [(kept.pk, 1)]
        assert photos.get(pk=photo.pk).pixel_note == pixel_note
        assert library.get(pk=kept.pk).pixel_note == pixel_note
        assert scenes.get(pk=scene.pk).piece == {"video": 1, "moment": 1}
        assert steps.get(pk=step.pk).photo_id == photo.pk
        assert steps.get(pk=step.pk).pictures_sent == step.pictures_sent
        assert produced.get(pk=picture.pk).sent == picture.sent

        MigrationExecutor(connection).migrate(latest)
        assert_current()
    finally:
        MigrationExecutor(connection).migrate(latest)
