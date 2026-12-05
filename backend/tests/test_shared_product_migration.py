"""Keep old ads and their media usable through the Product expansion and rollback."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from rest_framework.test import APIClient

from adforge import file_store
from agents.scene_agent.photos import evidence_photos
from jobs.ad_photos import photos_for_ad
from jobs.models import Job, ProducedItem, SceneStep
from jobs.notices import warnings_for_ad

from .conftest import owners_back

pytestmark = pytest.mark.django_db(transaction=True)


def test_existing_variant_keeps_its_picture_and_round_trips_its_own_inputs(
    api: APIClient,
) -> None:
    before = [("jobs", "0113_merge_photo_notes_and_session_ideas")]
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(before)
        # Rollback can leave independent migrations applied, including required scene fields.
        loader = MigrationExecutor(connection).loader
        old = loader.project_state(list(loader.applied_migrations)).apps
        session = old.get_model("chat", "Session").objects.create()
        messages = old.get_model("chat", "Message").objects
        attachments = old.get_model("chat", "Attachment").objects
        jobs = old.get_model("jobs", "Job").objects
        photos = old.get_model("jobs", "ProductPhoto").objects
        videos = old.get_model("jobs", "ProductVideo").objects
        library = old.get_model("jobs", "LibraryItem").objects
        scenes = old.get_model("jobs", "Scene").objects
        steps = old.get_model("jobs", "SceneStep").objects
        produced = old.get_model("jobs", "ProducedItem").objects

        shared_warning = {"kind": "page_photos_not_kept", "text": "Skipped one page photo."}
        variant_warning = {"kind": "legacy_scene_notice", "text": "Kept this variant."}
        first = jobs.create(
            session=session,
            product_url="https://shop.example/mug",
            page_text="First page",
            page_reviews=["My tea stays warm."],
            selling_facts={"rating": "4.5/5"},
            firecrawl={"files": {"page": "first-page.json"}},
            warnings=[shared_warning],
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
            warnings=[variant_warning],
        )
        photos.create(job=first, position=1, file="first.png", shows_product_colour=True)
        videos.create(job=first, position=1, kind="video", file="first.mp4")
        library.create(
            job=first, number=1, file="first.png", source={"came_from": "page_photo", "photo": 1}
        )
        video = videos.create(job=variant, position=1, kind="video", file="variant.mp4")
        pixel_note = "1024 x 1024 px, sharp"
        photo = photos.create(
            job=variant,
            position=1,
            file="variant.png",
            from_video=video,
            pixel_note=pixel_note,
            shows_product_colour=True,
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
        for seq, ad in enumerate((first, variant), 1):
            file = f"saved-ad-{seq}.mp4"
            produced.create(job=ad, kind="finished_ad", file=file)
            message = messages.create(
                session=session, seq=seq, role="agent", text=f"Ad {seq} is ready."
            )
            attachments.create(message=message, position=1, kind="video", file=file)
        legacy_page = (variant.product_url, variant.page_text, variant.firecrawl)

        def assert_current() -> None:
            original = Job.objects.get(pk=first.pk)
            ad = Job.objects.get(pk=variant.pk)
            assert not hasattr(ad, "page_text")
            assert not hasattr(ad, "photos")
            assert not hasattr(ad, "library")
            assert ad.product == original.product
            assert (ad.number, ad.product.page_text) == (2, "First page")
            assert ad.product.page_reviews == first.page_reviews
            assert ad.product.selling_facts == first.selling_facts
            assert ad.product.firecrawl == {"files": {"page": "first-page.json"}}
            assert list(ad.product.videos.values_list("file", flat=True)) == [
                "first.mp4",
                "variant.mp4",
            ]
            assert list(
                photos_for_ad(original).values_list("position", "shows_product_colour")
            ) == [(1, True), (2, False)]
            assert list(photos_for_ad(ad).values_list("position", "shows_product_colour")) == [
                (1, False),
                (2, True),
            ]
            assert warnings_for_ad(original) == [shared_warning]
            assert warnings_for_ad(ad) == [shared_warning, variant_warning]
            assert ad.product_photos == [2]
            assert photos_for_ad(ad).get(pk=photo.pk).pixel_note == pixel_note
            assert ad.product.library.get(pk=kept.pk).pixel_note == pixel_note
            saved = ProducedItem.objects.get(pk=picture.pk)
            [evidence] = evidence_photos(saved)
            assert evidence.library_number == 2
            assert (
                ad.product.library.get(number=evidence.library_number).file
                == evidence.file
                == photo.file
            )
            assert ad.product.library.get(pk=kept.pk).source == {
                "came_from": "look_frame",
                "video": 2,
                "second": 0.2,
            }
            assert SceneStep.objects.get(pk=step.pk).photo_id == photo.pk
            owners_back()
            response = api.get(f"/api/sessions/{session.pk}/")
            assert response.status_code == 200
            assert [
                (message["text"], message["attachments"][0]["url"])
                for message in response.json()["messages"]
            ] == [(f"Ad {i} is ready.", file_store.url(f"saved-ad-{i}.mp4")) for i in (1, 2)]

        MigrationExecutor(connection).migrate(latest)
        assert_current()

        MigrationExecutor(connection).migrate(before)
        restored = jobs.get(pk=variant.pk)
        assert (restored.product_url, restored.page_text, restored.firecrawl) == legacy_page
        assert restored.page_reviews == variant.page_reviews
        assert restored.selling_facts == variant.selling_facts
        assert restored.warnings == [variant_warning]
        assert restored.product_photos == [1]
        assert list(photos.filter(job_id=variant.pk).values_list("pk", "position")) == [
            (photo.pk, 1)
        ]
        assert list(videos.filter(job_id=variant.pk).values_list("pk", "position")) == [
            (video.pk, 1)
        ]
        assert list(library.filter(job_id=variant.pk).values_list("pk", "number")) == [(kept.pk, 1)]
        assert photos.get(pk=photo.pk).pixel_note == pixel_note
        assert photos.get(pk=photo.pk).shows_product_colour
        assert library.get(pk=kept.pk).pixel_note == pixel_note
        assert scenes.get(pk=scene.pk).piece == {"video": 1, "moment": 1}
        assert steps.get(pk=step.pk).photo_id == photo.pk
        assert steps.get(pk=step.pk).pictures_sent == step.pictures_sent
        assert produced.get(pk=picture.pk).sent == picture.sent

        MigrationExecutor(connection).migrate(latest)
        assert_current()
    finally:
        MigrationExecutor(connection).migrate(latest)
