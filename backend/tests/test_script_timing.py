"""How long a script and its lines may run, and when a finished scene is planned again. Plain
checks kept apart from tests/test_producer_checks.py so they run without a database."""

import pytest

from jobs.checks import target_length_fit
from jobs.models import Scene
from jobs.pace import END_CARD_SECONDS

from .test_producer_checks import POUR, SAID_OVER

# Lines of 12 and 13 words: whole clips of 5 and 6 seconds at 2.8 words a second.
TWELVE = " ".join(["word"] * 12)
THIRTEEN = " ".join(["word"] * 13)


@pytest.mark.parametrize(
    ("lines", "seconds", "fits"),
    [
        pytest.param([THIRTEEN, THIRTEEN], 12 + END_CARD_SECONDS, True, id="under 3 seconds over"),
        pytest.param([TWELVE, TWELVE, TWELVE], 15 + END_CARD_SECONDS, False, id="over 3 seconds"),
        pytest.param([TWELVE], 5 + END_CARD_SECONDS, True, id="shorter"),
    ],
)
def test_a_script_fits_a_15_second_target_when_its_whole_clips_run_up_to_3_seconds_over_it(
    lines: list[str], seconds: float, fits: bool
) -> None:
    # Each clip plays 0.6 seconds longer than its line, rounded up, at least 5 seconds, and the
    # end card follows them: those are what plays, so they are what must fit, as for an ad with
    # no length named.
    fit = target_length_fit(lines, 15)
    assert fit.seconds == pytest.approx(seconds)
    assert fit.fits is fits


@pytest.mark.parametrize(
    ("shows", "status"),
    [
        pytest.param("", "planned", id="shows something else"),
        pytest.param(POUR, "finished", id="shows the same"),
    ],
)
def test_a_finished_scene_is_planned_again_only_when_what_it_shows_changes(
    shows: str, status: str
) -> None:
    scene = Scene(line=SAID_OVER, shows=POUR, status=Scene.Status.FINISHED)

    scene.change_line(SAID_OVER, shows)

    assert scene.status == status
