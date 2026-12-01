"""The dropped fields leave historical ads and their assembly data intact."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from jobs import work
from jobs.models import Job


@pytest.mark.django_db(transaction=True)
def test_retiring_styles_keeps_finished_media_and_end_card_data() -> None:
    before = [
        ("chat", "0033_step_line_page_video_watch"),
        ("jobs", "0125_merge_video_watch_and_text_cuts"),
    ]
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(before)
        loader = MigrationExecutor(connection).loader
        old = loader.project_state(list(loader.applied_migrations)).apps
        session = old.get_model("chat", "Session").objects.create(pinned_ad_style="product_shots")
        product = old.get_model("jobs", "Product").objects.create(
            session=session, product_url="https://example.test/mugs", product_name="Stoneware Mug"
        )
        jobs = old.get_model("jobs", "Job").objects
        ad = jobs.create(
            session=session,
            product=product,
            number=1,
            ad_style="product_shots",
            style_choice={"style": "product_shots"},
            shots_plan={"story": "A handmade mug"},
            product_size="handheld",
            script_format="before and after",
            end_card={"accent": "#102938", "parts": []},
        )
        fallback = jobs.create(
            session=session,
            product=product,
            number=2,
            end_card_line="Hand-thrown",
            end_card_price="$24",
        )
        scene = old.get_model("jobs", "Scene").objects.create(
            job=ad,
            number=1,
            kind="silent",
            overlay="Hand-thrown",
            silent={"seconds": 4},
        )
        old.get_model("jobs", "ProducedItem").objects.create(
            job=ad,
            kind="finished_ad",
            file="finished.mp4",
            version=1,
            seconds=7,
            cuts=[{"start": 0, "end": 4, "overlay": scene.overlay}],
        )

        MigrationExecutor(connection).migrate(latest)

        reloaded = Job.objects.get(pk=ad.pk)
        assert reloaded.end_card == {"accent": "#102938", "parts": []}
        assert reloaded.scenes.get().overlay == "Hand-thrown"
        assert reloaded.scenes.get().silent == {"seconds": 4}
        (ad_file,) = reloaded.produced.all()
        assert ad_file.file == "finished.mp4"
        assert ad_file.cuts == [{"start": 0, "end": 4, "overlay": "Hand-thrown"}]
        default = work.end_card_parts(Job.objects.get(pk=fallback.pk), say=False)
        assert "Hand-thrown" in [part.text for part in default.parts]
        assert "$24" in [part.text for part in default.parts]
    finally:
        MigrationExecutor(connection).migrate(latest)
