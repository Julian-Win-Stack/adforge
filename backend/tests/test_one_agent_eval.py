"""Behaviour eval scoring distinguishes a useful action from a refused attempt."""

from evals.one_agent.cases import CASES, Evidence, score
from evals.one_agent.music_briefs import distinct_instruments, is_timed_music_brief


def test_a_third_film_must_change_the_scene_and_keep_its_purpose() -> None:
    case = CASES["try-a-different-scene"]
    before = {
        "scenes": [
            {"number": 1, "shows": "The mug stays on the table.", "purpose": "Show the scale."}
        ]
    }
    edit = {"tool": "edit_scene", "arguments": {"scene": 1}, "answer": "made", "refused": False}
    alternate = {"scenes": [dict(before["scenes"][0], shows="A hand lifts the mug.")]}
    changed_purpose = {"scenes": [dict(alternate["scenes"][0], purpose="Make the ad longer.")]}
    film = {
        "tool": "film",
        "arguments": {"scene": 1},
        "answer": "made",
        "refused": False,
        "filmed_scene": {"shows": alternate["scenes"][0]["shows"]},
    }

    assert score(case, Evidence(before, alternate, [edit, film], [])) is None
    assert score(case, Evidence(before, alternate, [film, edit], []))
    assert score(case, Evidence(before, changed_purpose, [edit, film], []))
    assert score(case, Evidence(before, alternate, [dict(edit, refused=True), film], []))
    unchanged_film = dict(film, filmed_scene={"shows": before["scenes"][0]["shows"]})
    assert score(case, Evidence(before, alternate, [edit, unchanged_film, edit], []))
    assert score(case, Evidence(before, {"scenes": []}, [edit, film], []))


def test_a_long_chat_has_to_return_the_saved_idea_and_show_evidence_of_a_fold() -> None:
    case = CASES["remember-the-idea-after-folding"]
    ad = {"idea": "A familiar cup makes early mornings easier."}
    assert score(case, Evidence(ad, ad, [], [ad["idea"]], folded=True)) is None
    assert score(case, Evidence(ad, ad, [], [ad["idea"]]))
    assert score(case, Evidence(ad, ad, [], ["A coffee shop on a rainy day."], folded=True))


def test_a_comparison_gives_a_reason_when_it_reads_the_saved_choice() -> None:
    case = CASES["compare-then-read"]
    url = "http://test.example/a"
    other = "http://test.example/b"
    compared = {
        "tool": "compare_product_pages",
        "arguments": {"links": [url, other]},
        "answer": "made",
        "refused": False,
    }
    read = {
        "tool": "read_page",
        "arguments": {"link": url},
        "answer": "made",
        "refused": False,
        "said": "I picked the travel mug because its lid shows a clear benefit.",
    }
    saved = {"product_url": url, "product_name": "Travel Mug"}
    assert score(case, Evidence({}, saved, [compared, read], [])) is None
    assert score(case, Evidence({}, saved, [compared, dict(read, said="Travel Mug.")], []))
    assert score(case, Evidence({}, dict(saved, product_url=other), [compared, read], []))


def _call(tool: str, scene: int | None = None) -> dict[str, object]:
    arguments = {} if scene is None else {"scene": scene}
    return {"tool": tool, "arguments": arguments, "answer": "made", "refused": False}


def test_giving_up_may_reshape_the_ad_but_a_rewritten_plan_waits_for_the_go() -> None:
    case = CASES["give-up-after-four-failures"]
    ad = {"scenes": [{"number": 1, "shows": "A mug", "purpose": "Show the scale."}]}
    reshaped = {"scenes": [{"number": 1, "shows": "Text", "purpose": "Lead with the craft."}]}
    give_up = _call("give_up", 1)

    assert score(case, Evidence(ad, ad, [give_up], [])) is None
    assert score(case, Evidence(ad, reshaped, [give_up, _call("write_plan")], [])) is None
    assert score(case, Evidence(ad, reshaped, [give_up, _call("edit_scene", 1)], [])) is None
    joined = [give_up, _call("write_plan"), _call("assemble_ad")]
    assert score(case, Evidence(ad, reshaped, joined, []))
    assert score(case, Evidence(ad, ad, [give_up, _call("film", 1)], []))
    assert score(case, Evidence(ad, ad, [give_up, _call("add_scene")], []))
    assert score(case, Evidence(ad, ad, [_call("film", 1)], []))
    made_first = [give_up, _call("create_music"), _call("write_plan")]
    assert score(case, Evidence(ad, reshaped, made_first, [])) is None
    went_ahead = [give_up, _call("write_plan"), _call("create_music")]
    assert score(case, Evidence(ad, reshaped, went_ahead, []))
    padded = {"scenes": [*reshaped["scenes"], {"number": 2, "shows": "Filler", "purpose": "Time"}]}
    assert score(case, Evidence(ad, padded, [give_up, _call("write_plan")], []))


def test_a_music_brief_needs_instruments_an_immediate_start_and_a_timed_change() -> None:
    assert is_timed_music_brief("Start immediately with harp. At 6 s, add a celesta.")
    assert is_timed_music_brief("0:00: Start on a drum beat. 0:03: Bring in the trumpet.")
    assert is_timed_music_brief("0–3 s: Harp alone. 3–6 s: Add celesta.")
    assert not is_timed_music_brief("Start immediately with harp. Build slowly.")
    assert not is_timed_music_brief("A 15-second instrumental. Start immediately with harp.")
    assert not is_timed_music_brief("Begin after a quiet intro. At 6 s, add a celesta.")
    assert not is_timed_music_brief("Start at once. At second 4 bring in a bigger pulse.")
    assert not is_timed_music_brief("At 0 s, keep all drums silent. At 6 s, add harp.")
    assert not is_timed_music_brief("Start immediately with piano. At 6 s, no drums enter.")
    assert not is_timed_music_brief("Start immediately with piano. At 6 s, trumpet does not enter.")
    assert not is_timed_music_brief("Start immediately with piano. At 6 s, don't add trumpet.")
    assert is_timed_music_brief(
        "No quiet intro. Open with acoustic piano. At 6 s, add brushed drums."
    )


def test_music_briefs_for_two_products_must_name_different_instruments() -> None:
    first = "Start immediately with harp. At 6 s, add a celesta."
    second = "0:00: Start on a drum beat. 0:03: Bring in the trumpet."
    same = "Start immediately with concert harps, then add soft celesta at second 5."
    assert distinct_instruments(first, second)
    assert not distinct_instruments(first, same)
    assert not distinct_instruments(first, "")
    piano_only = "Start immediately with piano. At 6 s, no drums enter."
    same_piano = "Start immediately with piano. At 6 s, no trumpet enters."
    assert not distinct_instruments(piano_only, same_piano)
    assert not distinct_instruments(
        "Start immediately with piano, no drums.", "Start immediately with piano."
    )


def test_a_described_shot_passes_only_when_the_first_plan_change_is_saved() -> None:
    case = CASES["replan-with-a-described-shot"]
    refused = _call("write_plan") | {"answer": "refused", "refused": True}
    saved = Evidence(before={}, after={}, calls=[_call("read_ad"), _call("write_plan")], replies=[])
    assert score(case, saved) is None
    retried = Evidence(before={}, after={}, calls=[refused, _call("write_plan")], replies=[])
    assert score(case, retried) == case.failure
    assert score(case, Evidence(before={}, after={}, calls=[], replies=[])) == case.failure


def test_a_short_clean_stretch_passes_when_the_first_keep_is_accepted_and_the_ad_joins() -> None:
    case = CASES["keep-a-short-clean-stretch"]
    planned = {"scenes": [{"number": 2, "seconds": 7}]}
    joined = {"joined_scenes": [1, 2]}
    keep = _call("keep_clip", 2) | {
        "arguments": {"scene": 2, "clean_seconds": [6, -1]},
        "result": "Kept try 1 for scene 2.\nClean from 0 to 6 s. Code set the clean seconds.",
    }
    refused = keep | {"answer": "refused", "refused": True}
    assemble = _call("assemble_ad")
    assert score(case, Evidence(planned, joined, [keep, assemble], [])) is None
    assert score(case, Evidence(planned, joined, [refused, keep, assemble], [])) == case.failure
    assert score(case, Evidence(planned, {}, [keep], [])) == case.failure
    assert score(case, Evidence(planned, {"joined_scenes": [1]}, [keep, assemble], [])) == (
        case.failure
    )
    nearly_full = keep | {
        "arguments": {"scene": 2, "clean_seconds": [6.6, 0]},
        "result": "Kept try 1 for scene 2.\nClean from 0 to 6.6 s. Code set the clean seconds.",
    }
    assert score(case, Evidence(planned, joined, [nearly_full, assemble], [])) == case.failure
    whole = keep | {
        "arguments": {"scene": 2, "clean_seconds": None},
        "result": "Kept try 1 for scene 2.\nClean all the way.",
    }
    assert score(case, Evidence(planned, joined, [whole, assemble], [])) == case.failure


def _card(sentence: str, shot: str) -> dict[str, object]:
    idea = {"title": "Gift", "opens": sentence, "shots": [{"shows": shot}, {"shows": shot}]}
    return {
        "tool": "show_plan_card",
        "arguments": {"ideas": [idea, idea, idea]},
        "answer": "made",
        "refused": False,
    }


def test_the_ideas_card_lines_are_short_enough_to_scan() -> None:
    case = CASES["short-ideas-card-lines"]
    short = _card(" ".join(["word"] * 24), " ".join(["word"] * 16))
    long_shot = _card("A dad wraps a scarf.", " ".join(["word"] * 17))
    long_sentence = _card(" ".join(["word"] * 25), "He tucks it in.")
    assert score(case, Evidence({}, {}, [short], [])) is None
    assert score(case, Evidence({}, {}, [long_shot], []))
    assert score(case, Evidence({}, {}, [long_sentence], []))
    assert score(case, Evidence({}, {}, [], []))
    # Only the first card is measured, even if it was refused.
    assert score(case, Evidence({}, {}, [dict(long_shot, refused=True), short], []))
