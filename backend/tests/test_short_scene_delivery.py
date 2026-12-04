"""The owner hears when a delivered scene plays much shorter than planned."""

from pathlib import Path
from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge import file_store
from chat import session_copy
from evals.owner_notes.chat import Chat
from jobs import assembly
from jobs.models import Job, ProducedItem

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, recorded, results_of, scripted_turns
from .test_assembly import clip, music
from .test_cut_windows import _keep_music
from .test_mixed_assembly import _finished_clip
from .test_one_agent_film import product_plan
from .test_producer_assemble import ads_shown

pytestmark = pytest.mark.django_db(transaction=True)


def _scenes_of_different_lengths() -> dict[str, Any]:
    plan = product_plan()
    return {
        **plan,
        "scenes": [
            {**scene, "seconds": seconds}
            for scene, seconds in zip(plan["scenes"], (5, 4), strict=True)
        ],
    }


@pytest.mark.real_ffmpeg
@pytest.mark.parametrize("the_plan", [_scenes_of_different_lengths()], indirect=True)
def test_a_shown_short_scene_is_reported_once_at_that_length(
    planned: None, producer: ScriptedProducer, api: APIClient, tmp_path: Path
) -> None:
    job = Job.objects.get()
    source = clip(tmp_path, "footage", seconds=5)
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, source, 5, last_word=1.8)
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=file_store.save("music.wav", music(tmp_path, seconds=18).read_bytes()),
        seconds=18,
    )

    producer.told(
        "Show me the edit with the shorter second shot.",
        (
            "set_cut_windows",
            {
                "windows": [
                    {"scene": 1, "key_moment_seconds": [0.4, 1.5]},
                    {"scene": 2, "start": 0, "length": 2.2},
                ]
            },
        ),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here is the edit.",
    )
    assert "Scene 2 uses clip seconds 0 to 2.2" in results_of("set_cut_windows")[-1]
    assert len(ads_shown(api, producer.session_id)) == 1
    expected = [("info", "Scene 2 plays 2.2 seconds. It was planned at 4.")]
    kind = "scene_plays_short"
    assert recorded(api, producer.session_id, kind=kind) == expected

    producer.told(
        "Use a slightly later moment, the same length.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 0.2, "length": 2.2}]}),
        ("assemble_ad", {}),
        "Here is the alternate edit.",
    )
    assert "Scene 2 uses clip seconds 0.2 to 2.4" in results_of("set_cut_windows")[-1]
    assert len(ads_shown(api, producer.session_id)) == 2
    assert recorded(api, producer.session_id, kind=kind) == expected

    producer.told(
        "Swap the scenes and shorten the new second scene to the same length.",
        ("reorder_scenes", {"order": [2, 1]}),
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 0, "length": 2.2}]}),
        ("assemble_ad", {}),
        "Here is the reordered edit.",
    )
    assert results_of("reorder_scenes")[-1].startswith("Changed the plan")
    assert "Scene 2 uses clip seconds 0 to 2.2" in results_of("set_cut_windows")[-1]
    assert len(ads_shown(api, producer.session_id)) == 3
    assert recorded(api, producer.session_id, kind=kind) == [
        *expected,
        ("info", "Scene 2 plays 2.2 seconds. It was planned at 5."),
    ]


@pytest.mark.parametrize("the_plan", [_scenes_of_different_lengths()], indirect=True)
def test_the_copy_does_not_repeat_a_short_scene_notice_on_its_next_join(
    planned: None,
    producer: ScriptedProducer,
    api: APIClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job.objects.get()
    source = clip(tmp_path, "saved-shots", seconds=5)
    for scene in job.scenes.all():
        _finished_clip(scene, source, 5, last_word=1.8)
    _keep_music(job, music(tmp_path, seconds=18).read_bytes())

    def encode(_: list[tuple[Path | None, assembly.Cut]], output: Path, **options: object) -> None:
        output.write_bytes(source.read_bytes())

    monkeypatch.setattr(assembly, "join", encode)
    producer.told(
        "Shorten the second shot.",
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 0, "length": 2.2}]}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
    )
    kind = "scene_plays_short"
    expected = [("info", "Scene 2 plays 2.2 seconds. It was planned at 4.")]
    assert recorded(api, producer.session_id, kind=kind) == expected
    assert job.session is not None
    copied = session_copy.copy(job.session)
    copied_job = copied.jobs.get()

    producer.fake_model.respond(
        "produce",
        *scripted_turns(
            ("set_cut_windows", {"windows": [{"scene": 2, "start": 0.2, "length": 2.2}]}),
            ("assemble_ad", {}),
        ),
    )
    Chat(str(copied.pk)).say("Use a slightly later moment at the same length.")
    assert copied_job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 2
    assert recorded(api, str(copied.pk), kind=kind) == expected
    copied_job.refresh_from_db()
    job.refresh_from_db()
    before = next(warning for warning in job.ad_warnings if warning["kind"] == kind)
    after = next(warning for warning in copied_job.ad_warnings if warning["kind"] == kind)
    assert after == before | {"scene_id": str(copied_job.scenes.get(number=2).pk)}
