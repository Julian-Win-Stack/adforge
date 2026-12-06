from agents.plan_words import lines_over_scenes, missing_planned, planned_words
from jobs.assembly import Cut
from jobs.models import Job
from jobs.words_page import Cut as TimingCut
from jobs.words_page import TimelineCut


def test_planned_words_keep_scene_positions_including_no_words() -> None:
    job = Job(
        chosen_plan={
            "plan_detail": {
                "scenes": [
                    {"words_on_screen": text}
                    for text in ("", "   ", " NoNe. ", "No.", "Nothing", "-", "NO WORDS.", " Hi! ")
                ],
            }
        }
    )
    assert planned_words(job) == ["", "", "", "", "", "", "", "Hi!"]
    assert planned_words(Job(chosen_plan=None)) == []


def test_timed_words_report_cut_positions_and_the_end_card() -> None:
    cuts: list[TimelineCut] = [
        Cut(
            scene=8,
            clip=None,
            clip_start=0,
            clip_end=0,
            start=0,
            end=1,
            overlay="",
            voice_clip_start=0,
            voice_clip_end=0,
            voice_start=0,
            voice_end=0,
        ),
        TimingCut(1.5, 3),
    ]
    html = """
        <p data-end="cut:1:end-0.2"> Early <em>mornings</em>! </p>
        <p data-start=".98" data-end="end-card:start+0.2">Across cuts</p>
        <p data-start="1.2" data-end="1.4">Between cuts</p>
        <p data-start="end-card:start">End card words</p>
        <p data-start="2.99" data-end="3.01">Too brief to overlap either</p>
        <p data-start="7" data-end="-1">Fitted to the whole ad</p>
        <section data-start="1" data-end="3">Parent words
            <p data-start="2" data-end="4">Child words</p>
        </section>
        <img data-start="0" alt="An image has no text">
        <p data-end="cut:3:end">Unresolved</p>
        <script data-start="0">Not shown</script>
    """
    assert lines_over_scenes(html, cuts, 4) == [
        '"Early mornings!" plays from 0 to 0.8 seconds, over scene 1.',
        '"Across cuts" plays from 0.98 to 3.2 seconds, over scene 1, scene 2, the end card.',
        '"Between cuts" plays from 1.2 to 1.4 seconds, over no scene.',
        '"End card words" plays from 3 to 4 seconds, over the end card.',
        '"Too brief to overlap either" plays from 2.99 to 3.01 seconds, over no scene.',
        '"Fitted to the whole ad" plays from 0 to 4 seconds, over scene 1, scene 2, the end card.',
        '"Parent words" plays from 1 to 3 seconds, over scene 2.',
        '"Child words" plays from 2 to 3 seconds, over scene 2.',
    ]


def test_missing_words_match_whole_normalized_words_without_caring_about_timing() -> None:
    job = Job(
        chosen_plan={
            "plan_detail": {
                "scenes": [
                    {"words_on_screen": "Early mornings, made easy!"},
                    {"words_on_screen": "Mug"},
                    {"words_on_screen": "no words"},
                ],
            }
        }
    )
    page = """
        <p data-start="cut:2:start"> EARLY mornings — <strong>made EASY</strong>.</p>
        <p>We sell mugs.</p><script>mug</script>
    """
    assert missing_planned(page, job) == ['Scene 2 planned "Mug"; the page does not show it.']
