"""Approved clip judge rules, pinned to their wording and behavior."""

from pathlib import Path

from gateway.catalog import (
    MODEL_FOR_PURPOSE,
    SLOW_ANSWER_SECONDS,
)
from jobs import clip_judge
from jobs.clip_judge import (
    FRAMES_PER_SECOND,
    MOTION_CHECK,
    PRODUCT_FRAMES_PER_SECOND,
)


def test_motion_only_describes_the_clip_and_has_no_quality_questions() -> None:
    assert set(clip_judge.MotionVerdict.model_fields) == {"look", "ordered_action", "seen_action"}
    for question in ("real_motion", "sudden_change", "does_what_was_ordered"):
        assert question not in MOTION_CHECK
    assert '"fail"' not in MOTION_CHECK


# Changed on purpose for #210 point 18 (spec 2 items 27 and 28; ticket #228): a clip that
# carries its sent list is judged with the judge build brief's words (handoffs/judge-build/
# brief.md, section 3): PRODUCT word for word from the hand test's harness (run.py
# PRODUCT_CHECK, pinned in tests/fixtures/clip_judge_product_check.txt), MOTION as proved with
# only its shop-photo paragraph replaced (the brief's MOTION_NEW); and it is first asked
# whether the references and the behaviour note show enough to judge the clip.
CLIP_MOTION_NEW_PARAGRAPH = (
    "Before the clip you are shown what the video API that made the clip was given: the "
    "reference pictures, each labelled as in the prompt, frames from the reference video when "
    "there was one, and the prompt itself. They tell you what the product is, what it is made "
    "of, how it is built and how a real one moves and behaves. Use them to know how a real one "
    "moves, and to describe what you see."
)


# Changed on purpose for #658, approved by Julian Nov 14, 2026: a hidden or turned-away
# part can look a different shape; only clearly visible faults fail the product check.
# #708 (Julian Nov 17, 2026): shape, colour and extra pieces only; no print or behaviour check.
# #1620 (Julian Dec 11, 2026): one "Not a fault" bullet added, a shiny surface turning dark or
# black; every other line unchanged.
def test_a_clip_with_its_sent_list_is_judged_with_the_judge_briefs_words() -> None:
    pinned = Path(__file__).parent / "fixtures" / "clip_judge_product_check.txt"
    assert clip_judge.PRODUCT_CHECK == pinned.read_text()
    proved_head = MOTION_CHECK[: MOTION_CHECK.index("You may also be shown")]
    assert clip_judge.MOTION_FROM_REFERENCES == proved_head + CLIP_MOTION_NEW_PARAGRAPH
    assert MODEL_FOR_PURPOSE["check_clip_product"] == "gpt-6.2-sol"


def test_the_judge_first_asks_whether_the_references_show_enough() -> None:
    # Spec 2 item 27 (Julian Oct 28 23:16): Claude's wording, the logic his.
    question = " ".join(clip_judge.REFERENCES_QUESTION.split())
    assert (
        "Your one question: do the references and the note show enough of the real product to "
        "judge what the clip does with it?"
    ) in question
    assert (
        '"product not shown" when the clip shows a side, a state or an action of the product'
    ) in question
    # Round 7 item 11 (Julian Oct 30 02:57): one detail not shown leaves the checks running.
    assert '"detail not shown" when the references and the note show the product' in question
    assert "You do not judge whether the clip is right." in question
    # Spec 2 item 28 (Julian Oct 28 22:38): every ask is told how this product behaves.
    assert clip_judge.SentClipCheckHandoff.model_fields["about_how_it_behaves"].default == (
        clip_judge.BEHAVIOUR_FRAME
    )


def test_the_clip_judge_runs_as_proved() -> None:
    # Decider call 10: the proof's wrong fails pick the model, sol for every check.
    for check in ("references", "product", "motion", "turn"):
        assert MODEL_FOR_PURPOSE[f"check_clip_{check}"] == "gpt-6.2-sol"
        # Each ask may take as long as the harness waited.
        assert SLOW_ANSWER_SECONDS[f"check_clip_{check}"] == 600
    # PRODUCT at 10 frames a second (SIDES' phone-flip rate, Julian's yes 2026-10-14 18:30; it
    # was 5 stills, call 9), MOTION at 5 frames a second, each asked once: the vote is gone
    # (Julian 2026-10-22 21:09, "drop the vote").
    assert (PRODUCT_FRAMES_PER_SECOND, FRAMES_PER_SECOND, clip_judge.ASKS) == (10, 5, 1)


# The photo picker's lines for hidden pictures, every record photo and video players, as the
# 126-page test proved them (runs/photo-video-pick-test/run.py, Julian's yes 2026-10-19 20:53).
# Gallery videos: every one in the gallery, picked by where it sits, not by its frame (Julian
# 2026-10-22 03:01, "it's just a prompt change").
# Official-photo line-ups: kept with the product named, not left out (requirement 25, Julian
# 2026-10-26 20:47, "we shouldn't drop this, instead tell which one is the product"; ruled for
# #212 on 2026-10-29).


def test_everything_the_clip_judge_is_told_is_the_version_its_rulings_name() -> None:
    # Each ruling names the version of all the judge was told (clip_judge.wording_version):
    # its questions, the behaviour note's frame, labels, frame rates, handoffs and answer forms
    # with every field's words. They are Julian's to change (project rule, 2026-10-12): a
    # change to any of them needs his yes and a new version pinned here. Round 7 item 11
    # (Julian Oct 30 02:57): the first question's two "not shown" verdicts, DETAIL_LEFT_OUT.
    # #693 (Julian Nov 16, 2026): retire the owner-change question and MOTION call.
    # #708 (Julian Nov 17, 2026): narrow PRODUCT and its answer notes; keep PASS_THROUGH.
    # #1620 (Julian Dec 11, 2026): a shiny surface turning dark is not a fault.
    # Dec 31, 2026 (Julian's go): one more question, TURN_CHECK, told to the Producer and never a
    # fail.
    assert clip_judge.wording_version() == "9847802545"
    # #514 (#520): scene-agent reference labels and colour rule.
    assert clip_judge.wording_version(scene=True) == "5685ab6d17"
    # #327: talking clips expect a moving mouth.
    assert clip_judge.TALKING_SCENE_CONTEXT == (
        "The woman talks on camera in this clip; her mouth moving is expected."
    )
    assert clip_judge.wording_version(scene=True, talking=True) == "05088f090d"


# A table, chart or diagram is a chart, and a line-up shows this product itself as a picture


def test_the_clip_product_export_identifies_every_current_wording_variant() -> None:
    import hashlib

    from evals.clip_product import JUDGE, JUDGE_WORDING_VERSIONS

    product_hash = hashlib.sha256(clip_judge.PRODUCT_CHECK.encode()).hexdigest()[:12]
    assert JUDGE == f"PRODUCT_CHECK sha256:{product_hash}"
    assert JUDGE_WORDING_VERSIONS == {
        clip_judge.wording_version(scene=scene, talking=talking, gender=gender)
        for scene in (False, True)
        for talking in (False, True)
        for gender in ("woman", "man")
    }
