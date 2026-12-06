"""The FFmpeg volume expressions for the ad's chosen music mix."""

from jobs.assembly import music_level
from jobs.music_mix import MusicMix, MusicMoment


def test_music_uses_the_alone_level_without_speech() -> None:
    assert music_level([], MusicMix(under_voice=0, alone=0.8)) == "0.8"


def test_music_dips_to_the_chosen_level_during_speech() -> None:
    mix = MusicMix(under_voice=0.125, alone=0.8)

    assert music_level([(2.0, 3.5)], mix) == (
        "0.8-0.675*clip(min((t-2.000)/0.2+1,(3.500-t)/0.5+1),0,1)"
    )


def test_a_moment_overrides_the_music_mix_for_its_stretch() -> None:
    mix = MusicMix(under_voice=0.1, alone=0.9, moments=(MusicMoment(start=8, end=9.5, level=0.6),))

    assert music_level([(7.0, 9.0)], mix) == (
        "if(gte(t,8.0)*lt(t,9.5),0.6,0.9-0.8*clip(min((t-7.000)/0.2+1,(9.000-t)/0.5+1),0,1))"
    )


def test_fitting_music_reports_level_and_timing_changes_and_keeps_override_order() -> None:
    mix = MusicMix(
        under_voice=-0.5,
        alone=1.2,
        moments=(
            MusicMoment(start=8, end=-2, level=0.3),
            MusicMoment(start=5, end=11, level=1.5),
            MusicMoment(start=4, end=4, level=0.1),
        ),
    )

    fitted, notes = mix.fitted(10)

    assert (fitted.under_voice, fitted.alone) == (0, 1)
    assert [(moment.start, moment.end, moment.level) for moment in fitted.moments] == [
        (0, 8, 0.3),
        (5, 10, 1),
    ]
    assert notes == [
        "Music level under_voice -0.5 is outside 0 to 1, so code set it to 0.",
        "Music level alone 1.2 is outside 0 to 1, so code set it to 1.",
        "Music moment 1 plays from second 0 to 8, fitted by code into the 10-second ad.",
        "Music level for moment 2 1.5 is outside 0 to 1, so code set it to 1.",
        "Music moment 2 plays from second 5 to 10, fitted by code into the 10-second ad.",
        "Music moment 3 was dropped because it has no duration within the 10-second ad.",
    ]
    assert (
        music_level([], fitted) == "if(gte(t,5.0)*lt(t,10.0),1.0,if(gte(t,0.0)*lt(t,8.0),0.3,1.0))"
    )


def test_the_default_music_mix_needs_no_fitting() -> None:
    fitted, notes = MusicMix().fitted(10)

    assert fitted.record() is None
    assert notes == []
