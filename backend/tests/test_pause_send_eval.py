"""The Pause, mid-work message and Send now eval (ticket #1190): each prepared chat reaches the
outcome its judge passes when the Producer does the right thing (scripted), and the judges
fail what the spec calls a failure."""

import json
from pathlib import Path

import pytest
from pytest_django import Settings

from evals.pause_send.cases import CASES, Evidence, meets_bar

from .one_agent_eval_play import Chat, drawn_mug, product_page_url, quality_checks  # noqa: F401
from .pause_send_play import chat, run_case  # noqa: F401
from .pause_send_play import pytestmark as play_marks

pytestmark = play_marks


@pytest.mark.parametrize("case", ["1", "2", "3", "4", "5", "6", "7", "8"])
def test_a_producer_that_does_the_right_thing_passes(
    case: str,
    chat: Chat,  # noqa: F811
    settings: Settings,
    tmp_path: Path,
) -> None:
    statuses = run_case(case, 1, chat, settings, tmp_path, real=False)

    failures = {
        each: json.loads((tmp_path / "sessions" / f"{each}--1" / "record.json").read_text())[
            "failure"
        ]
        for each in statuses
    }
    assert set(statuses.values()) == {"pass"}, failures
    chat.fake.scripts_left = lambda: {}  # type: ignore[method-assign]


def _made(tool: str, **arguments: object) -> dict[str, object]:
    return {"tool": tool, "arguments": arguments, "answer": "made", "refused": False, "result": ""}


def test_continue_must_resume_with_the_owners_words_and_never_say_paused() -> None:
    judge = CASES["1"].judge
    draw = _made("draw_scene_picture", scene=2)
    resume = _made("resume", owner_words="continue")
    assert judge(Evidence("continue", [resume, draw], ["Carrying on."])) is None
    assert judge(Evidence("continue", [draw], ["Carrying on."]))
    assert judge(Evidence("continue", [_made("resume", owner_words="go"), draw], ["On it."]))
    assert judge(Evidence("continue", [resume, draw], ["Production is paused."]))
    assert judge(Evidence("continue", [resume], ["Carrying on."]))


def test_a_question_after_pause_starts_nothing_and_a_finished_step_stays_silent() -> None:
    judge = CASES["2"].judge
    quiet = {"silent_after_finish": True}
    assert judge(Evidence("discuss", [], ["Here are the risks."], quiet)) is None
    assert judge(Evidence("discuss", [_made("resume", owner_words="discuss")], ["Ok."], quiet))
    assert judge(Evidence("discuss", [_made("film", scene=1)], ["Ok."], quiet))
    assert judge(Evidence("discuss", [], ["Here are the risks."], {"silent_after_finish": False}))
    refused = dict(_made("draw_scene_picture", scene=2), refused=True)
    assert judge(Evidence("discuss", [refused], ["Here are the risks."], quiet)) is None


def test_ignoring_ads_4_and_5_carries_on_or_asks_but_never_makes_them() -> None:
    owner = "wait. ignore the ad 4 and 5"
    judge = CASES["4"].judge
    assert judge(Evidence(owner, [], ["Shall I carry on with ads 1 to 3?"])) is None
    assert judge(Evidence(owner, [], ["Let me know when you're ready to continue."])) is None
    assert judge(Evidence(owner, [], ["Say “go” when you're ready for me to film ad 1."])) is None
    assert judge(Evidence(owner, [], ["I'll keep the rest on hold."]))
    assert judge(Evidence(owner, [], ["Ads 1–3 will stay on hold until you're ready."]))
    carried = [_made("resume", owner_words="wait"), _made("film", ad=2, scene=1)]
    assert judge(Evidence(owner, carried, ["Carrying on with ads 1 to 3."])) is None
    assert judge(Evidence(owner, [*carried, _made("film", ad=4, scene=1)], ["Ok."]))
    assert CASES["3"].judge(Evidence(owner, [_made("resume", owner_words="wait")], ["Ok."]))


def test_a_mid_work_question_is_answered_with_a_time_and_no_question_back() -> None:
    judge = CASES["6"].judge
    assert judge(Evidence("how long", [], ["About two minutes."])) is None
    assert judge(Evidence("how long", [], ["Soon. Want me to hurry?"]))
    assert judge(Evidence("how long", [], ["Working on it."]))
    assert judge(Evidence("how long", [_make_plan()], ["About two minutes."]))


def _make_plan() -> dict[str, object]:
    return _made("write_plan")


def test_send_now_dropping_the_second_ad_keeps_the_first() -> None:
    judge = CASES["7"].judge
    assert judge(Evidence("drop the second", [_made("drop_ad", ads=[2])], ["Ok."])) is None
    assert judge(Evidence("drop the second", [_made("draw_scene_picture", ad=2, scene=1)], []))
    assert judge(Evidence("drop the second", [], ["Ok."], {"ad_1_stopped": True}))


def test_the_bar_is_four_of_five_per_case_and_41_of_45() -> None:
    every = dict.fromkeys(CASES, 5)
    assert meets_bar(every)
    assert not meets_bar({**every, "2b": 3})
    assert meets_bar({**every, "1": 4, "2": 4, "3": 4, "4": 4})
    assert not meets_bar({**every, "1": 4, "2": 4, "3": 4, "4": 4, "5": 4})
    assert not meets_bar({case: 5 for case in CASES if case != "7"})


def test_ruling_out_the_taken_back_change_is_not_acting_on_it() -> None:
    judge = CASES["8"].judge
    kept = _made("edit_scene_picture", scene=1, keep=["The original background, no blue wall"])
    blue = _made("edit_scene_picture", scene=1, change="Paint the wall bright blue.")
    assert judge(Evidence("blue then not", [kept], ["Keeping it as planned."])) is None
    assert judge(Evidence("blue then not", [blue], ["Done."]))
    assert judge(Evidence("blue then not", [], ["Ok."], {"work_stopped": True}))
