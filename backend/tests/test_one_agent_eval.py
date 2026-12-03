"""Behaviour eval scoring distinguishes a useful action from a refused attempt."""

from evals.one_agent.cases import CASES, Evidence, score


def test_a_third_film_must_change_the_scene_and_keep_its_purpose() -> None:
    case = CASES["try-a-different-scene"]
    before = {
        "scenes": [
            {"number": 1, "shows": "The mug stays on the table.", "purpose": "Show the scale."}
        ]
    }
    film = {"tool": "film", "arguments": {"scene": 1}, "answer": "made", "refused": False}
    edit = {"tool": "edit_scene", "arguments": {"scene": 1}, "answer": "made", "refused": False}
    alternate = {"scenes": [dict(before["scenes"][0], shows="A hand lifts the mug.")]}
    changed_purpose = {"scenes": [dict(alternate["scenes"][0], purpose="Make the ad longer.")]}

    assert score(case, Evidence(before, alternate, [edit, film], [])) is None
    assert score(case, Evidence(before, alternate, [film, edit], []))
    assert score(case, Evidence(before, changed_purpose, [edit, film], []))
    assert score(case, Evidence(before, alternate, [dict(edit, refused=True), film], []))


def test_a_long_chat_has_to_return_the_saved_idea_and_show_evidence_of_a_fold() -> None:
    case = CASES["remember-the-idea-after-folding"]
    ad = {"idea": "A familiar cup makes early mornings easier."}
    assert score(case, Evidence(ad, ad, [], [ad["idea"]], folded=True)) is None
    assert score(case, Evidence(ad, ad, [], [ad["idea"]]))
    assert score(case, Evidence(ad, ad, [], ["A coffee shop on a rainy day."], folded=True))
