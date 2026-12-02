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
