"""Approved picture check rules, pinned to their wording and behavior."""

from gateway.catalog import (
    MODEL_FOR_PURPOSE,
)
from jobs.picture_check import (
    ASKS,
    FAILS_TO_FAIL,
    MOST_REDRAWS,
    PICTURES_SHOWN,
    STARTING_PICTURE_CHECK,
)

# A21: the start-picture judge, word for word as tested on 98 pictures Julian graded
# (PARTS_WITH_PHOTO in /mnt/project-files/evals/picture-judge/prompts.py): with the shop photo
# on gpt-6.1-sol, 3 asks failing on 2, it caught 6 of his 10 wrong pictures 5 runs of 5 and
# failed none of 52 good ones (Julian's yes 2026-10-10 23:05, decisions/built-picture-judge.md).
THE_JUDGE_AS_TESTED = """\
You check an AI-drawn photo before it is animated into a video ad. Picture models sometimes \
draw objects that cannot exist, such as a car with headlights on its back, a door hinged on \
both sides, or a hand with six fingers. Find those, and only those.

Work in two steps.
1. Look before you judge. For each main object in the picture (the products, devices, \
furniture and tools, and any hands holding them), write down which side of it faces the \
camera and every part you can see on that side, and where. Describe what is actually drawn, \
not what such an object usually has. Look closely at small parts: lenses, buttons, screens, \
spouts, caps, hinges, handles, fingers.
2. Then judge each object: could a real one of that object, seen from that side, show \
exactly those parts in exactly those places? Compare with how the real object is built: which \
parts sit on which side, and what you could and could not see from one viewpoint at once.

Decide "fail" only when you are sure something is physically impossible: a part on a side \
where the real object can't have it, two sides of one object seen at once, a part fused \
into another, a body part that can't be. Decide "pass" for everything else, including small \
differences in shape, size or proportion, odd but possible poses, blurry or unreadable \
print, dirt or mess, lighting, and anything merely unusual or unlikely.

You may also be shown one shop photo of the product. It tells you what the product is and \
how it is built: which parts it has and where they sit. Use it only for that. Ignore the \
photo's background, setting and anything being done with the product; only the product \
itself matters. Never compare the two pictures: differences in size, shape, angle, distance, \
colour, label or print are not a fail, and the product may be held, turned, upside down or \
partly hidden. Fail the product only if it shows a part a real one can't have there, two \
sides at once, or a label that didn't turn with it."""


def test_the_start_picture_judge_is_unchanged_from_the_one_tested() -> None:
    assert STARTING_PICTURE_CHECK == THE_JUDGE_AS_TESTED
    assert PICTURES_SHOWN == "The picture to judge is first; the shop photo, when shown, is second."


def test_the_start_picture_judge_runs_as_tested() -> None:
    assert MODEL_FOR_PURPOSE["check_starting_picture"] == "gpt-6.2-sol"
    assert (ASKS, FAILS_TO_FAIL) == (3, 2)
    # Julian 2026-10-10 21:48: two redraws, then the run stops.
    assert MOST_REDRAWS == 2


# #350 retires the three motion questions with Julian's approval. PRODUCT's question,
# model and frame rates remain pinned below.


def test_the_picture_check_keeps_its_two_approved_questions_word_for_word() -> None:
    """End pictures keep both as approved. A starting picture swaps question 1's last
    sentence for question 4, the "side or part no photo shows" rule (Julian, Nov 6 06:13).
    Both forgive very tiny letters but not the brand name or main logo words (Julian, Nov 8)."""
    from agents.scene_agent.picture_check import instructions

    end = " ".join(instructions(starting=False).split())
    starting = " ".join(instructions(starting=True).split())
    question_1 = (
        "1. Does the product, with what is inside it, look the same as in its photos: its shape, "
        "colours, parts, printed words and contents? Where the photos don't show a part, the "
        "page's words say how it looks. Very tiny letters, such as the fine print on a label, "
        "don't fail it. Big letters, such as the brand name and the main logo words, must still "
        "match."
    )
    assert f"{question_1} A part the photos never show, drawn plausibly, doesn't fail it." in end
    assert f"{question_1} Question 4 covers sides and parts the photos never show." in starting
    question_2 = (
        "2. Does anything in the picture break physics: something no real camera could film, "
        "such as a person brushing hair with no head under it, a hand that isn't joined to an arm, "
        "an object floating, or a thing passing through another? A slightly wrong hand "
        "doesn't fail it."
    )
    assert question_2 in end
    assert question_2 in starting
