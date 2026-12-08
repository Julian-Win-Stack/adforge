# Evals

Evals answer two things: does a check in the app agree with Julian's grades, and what does the agent still fail. This folder is their one home.

## Rules (Julian, Nov 5, issue #384)

Evals are built so Julian can keep extending the project and make the agent better, not to hand anyone a number. So every eval:

- **Saves every grade** in one format with its inputs, so the labeled set grows every round.
- **Lives in the repo** and runs with one command, not as a one-off thread script.
- **Tests what the owner sees**, never prompt rules, so it survives the next redesign.
- **Tests the failure, not the rule, at the earliest step where it shows.** A case asks "did the failure that rule A prevents come back?", never "did the AI follow rule A?". A made-up claim is tested on the script; a side flip only shows in the clip, so it's tested there.
- **Comes in two kinds:** regression (what works keeps working, run on every change) and capability (hard cases the agent fails today: the to-do list).

## The Ideas card

The Producer proposes Ideas and waits for the owner's go. The card checks that the available pictures show the selected product option when the pictures are labelled by option. The plan carries that selection forward. Evals that start from a link answer through the chat, just like pressing "Use the agent's picks". The regression runner also takes `--plan N` to select an Idea by number. The owner-notes runner uses the recommended idea and answers. [Regression runner](regression/README.md)

## Cases

One file per question: `cases/<question>.jsonl`, one case per line. A question is one yes/no a check answers, for example `fact_check` ("does the plan claim something the product page doesn't back?"). A case is one thing Julian graded:

```json
{
  "id": "r9-mudbuster-clip-3936",
  "kind": "capability",
  "half": "score",
  "inputs": {
    "handoff": {"...": "what the check was given, as the app sent it (the ModelCall handoff)"},
    "files": ["project-files:runs/round-9/<path to the clip>"]
  },
  "label": "fail",
  "reason": "<Julian's exact words>",
  "source": {"round": "9", "ad": "<ad folder>", "graded_at": "<UTC time>", "from": "<his grade file>"},
  "verdicts": [
    {"verdict": "pass", "reason": "<the check's own reason>", "judge": "<system prompt hash or ModelCall id>", "model": "<model>", "at": "<UTC time>"}
  ]
}
```

| Field | Meaning |
|---|---|
| `id` | Unique in its file. Suggested shape `r<round>-<ad>-<what>-<pk>`. |
| `kind` | `capability` (the agent's output failed) or `regression` (it passed, must keep passing). Set from his label when added; a capability case moves to regression by hand once a re-run of the agent passes. |
| `half` | `tune` or `score`, fixed by the id: `evals.cases.half_for(id)`. Never picked by hand. Tune a check's prompt on `tune` only; score it on `score`. |
| `inputs.handoff` | What the check was given, as the app sent it. |
| `inputs.files` | Pictures and clips stay out of git (big, and the repo is public). Each path starts with where it lives: `project-files:`, `azure:` (the box's media) or `mac:` (Julian's archive). |
| `label` | `pass` or `fail`: Julian's only, never Claude's guess. One exception: a **planted** case (`source.from` is `"planted"`), a mistake written into a real output on purpose to test that a check catches it, is labelled `fail` by how it was made, and its `reason` says what was planted and why the inputs don't back it. When Julian rules on a planted case, his label and words replace those and `source.from` names his grade file. |
| `reason` | His exact words. Empty is allowed for a pass only. |
| `source` | `round`, `ad`, `graded_at`, `from` (his grade file). |
| `verdicts` | What the check said (`pass`, `fail` or `unsure`), newest last. Today's checks save their inputs and answer for every call in `gateway.ModelCall` (`handoff`, `images`, `output`, `system_prompt`), so verdicts can be filled from past runs without paying again. |

**Adding a case:** append one line to the question's file, with `half` set to `half_for(id)`, then run the command below. It refuses the whole file if any case is malformed (missing or unknown field, label not pass/fail, a fail without his words, wrong half, bad file prefix, repeated id, not UTF-8) and names the file and line.

## The command: 4 boxes

From `backend/`, free (reads the case files only, calls no model):

```
uv run python -m evals.boxes [<question> ...] [--judge <id>]
```

No question means every file in `cases/`. Each case is counted by its newest verdict, or the newest from `--judge`. Per question, per half (tune, score):

| Box | Means |
|---|---|
| both pass | Check and Julian agree it's fine. |
| both fail | Check caught what Julian failed. |
| judge fails his pass (false alarm) | A needless redo: money. |
| judge passes his fail (miss) | A bad result reaches the owner. |
| judge unsure | Counted on its own, never folded into pass or fail. |
| no verdict yet | The check has no verdict on this case (or none from `--judge`). |

Then every false alarm, miss and unsure case: id, his label and words, the check's verdict and reason. Then how many cases are capability and regression. Counts, not percentages.

## Questions

| id | The question | Earliest step where the failure shows | Check that answers it today |
|---|---|---|---|
| `fact_check` | Does a scene's line, or what it shows, claim something the product page, the shop owner or the product photos don't back? | The script, before any picture or clip | Standalone saved-case eval `evals/fact_check.py:check` (prompt `jobs/checks.py:FACT_CHECK_INSTRUCTIONS`) |
| `on_screen` | Would a shop show this exact library picture, as it is, full-screen or on the closing card of a paid ad? | The library, before a picture is shown | `jobs/on_screen_check.py:check` (prompt `INSTRUCTIONS`) |
| `clip_product` | Is the product in the B-roll clip the real one (as in the reference photos), and does it behave like the real one? | The clip | The clip judge's product check (`PRODUCT_CHECK`, call purpose `check_clip_product`): `jobs/clip_judge.py:judge_clip` |
| `presenter_real_person` | Does the presenter feel like a real person (natural voice with expression, natural face)? | Finished ad | None |
| `hook_stops_scroll` | By 2 s can you name the product type and the problem or payoff, and does something move early? | Finished ad | None |
| `emotional_after` | Does at least one shot show how life feels after using it? | Finished ad | None |
| `broll_real_use` | Does this B-roll scene show the product really used for what she says, and look good? | Clip | None |
| `realistic_grip` | Does she hold the product in a realistic way in this scene? | Clip | None |
| `clip_real_product` | Is the product in this clip the real one: same shape, parts, colours and printed words as the page photos? | Clip | None (the clip judge's product check is the app's own) |
| `clip_possible` | Does nothing in this clip bend, float, pass through something, appear from nowhere or move in a way that can't happen? | Clip | None |
| `clip_substance_real` | Does the foam, cream, liquid or powder look and behave like the real product? | Clip | None |
| `clip_camera_natural` | Does the camera move naturally (in and stays in, never in and back out)? | Clip | None |
| `picture_looks_natural` | Do the presenter and the room look like one real photo, not a person pasted onto a background? | Starting picture | None |
| `plan_real_use` | Is the product used the way the page shows it is used? | Plan | None |
| `consistent_across_scenes` | Is the product, and what it's used with, the same in every scene? | Finished ad | None |
| `viewer_knows_product` | Can a viewer tell what kind of product this is, and is it sold as what it is? | Plan | None |

Some faults no model can judge yet: a person pasted onto the background (`picture_looks_natural`), hair passing through a brush, the wrong hand for the side of the body, and the presenter. Julian checks these by eye, and the eval judge leaves them out: [human-only-checks.md](human-only-checks.md).

### fact_check

A case is one scene of a script. `inputs.handoff` is the whole fact check handoff as the app sent it (a `jobs.checks.FactCheckHandoff`), `inputs.scene` is the scene the case is about, and `inputs.files` are the product photos the app showed, in their order. Today every case is planted: one scene of a real script changed into a made-up claim, the rest of the script left as the planner wrote it. So until Julian grades real lines the check failed, "both pass" and "false alarm" stay empty, and a check that failed everything would look perfect. The command therefore also prints how many of the unchanged scenes in the same scripts it failed: if that number jumps after a prompt change, the check has grown too strict. A planted case's `kind` is `regression` when the check caught it on its first run and `capability` when it missed.

The photo labels are approximate: the app labels a photo by its position on the page ("Photo 4", plus where in the video a still was cut), and the saved inputs don't keep those labels, so the command numbers the photos 1, 2, 3 in order.

Re-ask today's check on every case, appending its verdict (text runs on Azure, which Julian pays for, so keep runs reasonable; reads photos from `PROJECT_FILES`, default `/mnt/project-files`):

```
uv run python -m evals.fact_check [--ids <id> ...]
uv run python -m evals.boxes fact_check
```

Scenes of one script are checked in one call, and photos are shown only when a scene has a "shows", as the app does. Each verdict's `judge` is a hash of the prompt, so `--judge` counts one prompt's verdicts apart from another's.

### clip_product

A case is one B-roll clip. `clip_product` cases come from rounds already run (9, 11, 12), written by `python -m evals.clip_product` (how to run it is in its docstring). A clip the judge passed in an ad Julian watched, that he said nothing about, is a pass by his rule "no feedback = pass"; clips he said anything about (a tap, words, or a note naming the scene) and clips the judge failed or was unsure about need his answer first. His labels and the page he gave them on: `project-files:runs/clip-product-eval/`.

### Past grades, rounds 9-15 (clip_real_product, clip_possible, clip_substance_real, clip_camera_natural, picture_looks_natural, plan_real_use, consistent_across_scenes, viewer_knows_product)

Filed from Julian's grades on rounds 9 and 11-15 (spec #598, step 3): his clip taps and words, and his whole-ad notes, matched to the clip, scene or ad they name on each round's grading page. A fail's `reason` is his words verbatim, copied from the note it came from, so one note can be the reason for more than one case. Passes are his own clip passes, plus, by his rule "no feedback = pass", every clip in a finished ad he graded whose scene nothing he said touches (its `reason` says so). Scenes he said anything about that fits no question, and tap-only fails with no words, are left out. `clip_substance_real` passes are only scenes that show a foam, cream, liquid or powder. Soft questions (`clip_camera_natural`, `picture_looks_natural`, `viewer_knows_product`) hold only his complaints so far: passes need his labels. Clips and pictures are on the Azure box (`azure:media/`). The script that wrote them, with the table of which note went to which question: `project-files:runs/past-grades-into-cases/build.py`.

### Success goals (presenter_real_person, hook_stops_scroll, emotional_after, broll_real_use, realistic_grip)

These five come from Julian's success goals (quality-eval step 2, Nov 7 2026). He ticked yes or no for every finished ad from rounds 11 and 12 and for 2 Creatify Ad Agent ads he liked, on a labeling page with no old grades or judge verdicts shown. A tick has no words of its own, so a fail's `reason` says which tick he gave, plus his note when he wrote one. Scenes where nobody holds the product have no grip case. Videos stay out of git: round ads under `azure:media/`, Creatify ads under `project-files:runs/creatify-agent-test/`.

The labels are lopsided: every round 11 and 12 ad fails the three whole-ad questions, only the 2 Creatify ads pass them, and grip has 1 fail in 80. Add more good ads before tuning a check on those.

## One agent (capability eval, #1045)

Each case opens a prepared synthetic chat, sends an owner request, and checks the
resulting tool calls and saved ad. The cases cover failed takes, the two retry windows,
delivery after a give-up, named speakers, music, an owner scene change, folding, and the
rules moved out of the system instructions in #1039. `evals/one_agent/cases.py` names
the failure each case looks for. Grades come from code checks, not a second model.

From `backend/`, check the prepared states before paying for any turns:

```sh
uv run python -m evals.one_agent --prepare --parallel 3 --out /tmp/one-agent-preflight
```

Run the eval by hand with a separate output folder and the app's configured OpenAI or
Azure text credentials. With no mode flag the command prints the estimate and exits.

```sh
uv run python -m evals.one_agent --out /path/to/one-agent-grades --yes
```

Only the Producer's turns after setup use real text. Media, web scraping, transcription,
and judges use the test fakes. `--cases ID ...` selects cases. `--fake` writes the same
record format without calling a real model. Use a separate folder for faked results.
The pause control is verified with fakes because the app handles that button directly.
The real run checks its text budget between turns and skips cases already recorded.

The folder keeps a `summary.json` with pass, fail, error and missing counts, a `pytest.log`,
and `sessions/<case>--1/record.json` files with the owner message, tool records in the
shared `evals.tool_calls` format, resulting saved state and text cost. A failed grade
describes a behaviour to review. A provider or setup error is counted separately.

`no-second-go` (#1181) answers the Ideas card with the recommended idea, as the card's button
does, and passes when a first plan is saved and making starts after it with no go ask in the
Producer's own words. It reads the model's text before code removes a go ask, so it measures
the model. On Dec 4 2026 main asked in 5 of 5 chats and the fixed wording in 0 of 5.

`keep-a-short-clean-stretch` (#1267) prepares an ad whose scene 1 is kept with spare footage
and whose scene 2 (not the key moment) came back with its handle gone in the last second.
Faked clips show the drawn mug, so the Producer sees the flaw. It passes when the first
`keep_clip` of scene 2 keeps a clean stretch more than half a second short of the plan, is
not refused, and the ad joins with both scenes. A chat costs about $1 of text: pass
`--usd-per-chat 1.20`. On Dec 6 2026, main refused that keep in 3 of 3 chats and the
Producer filmed scene 2 again; with the change all 3 keeps were accepted with no new film.

`short-ideas-card-lines` (#1257) asks a page-read chat for three ideas and measures the first
`show_plan_card` call, refused or not: it passes when every idea's whole-ad sentence has at most
24 words and every shot line at most 16. The app itself never counts words; the boxes'
descriptions only advise. On Dec 5 2026 main passed 1 of 3 chats (shot lines up to 19 words)
and the branch 3 of 3 (sentences 14 to 16 words, shot lines 9 to 14).

### Timed music briefs (#1143)

The two cases give the Producer short plans for an invented paper lantern and a desk pinball
kit. The eval records each music service request and looks for an immediate start, a timed
change and different instruments across the two products. The music generator uses the fake.

Select both cases so the runner can compare their requests. Use `--prepare` to exercise the
prepared chats or `--fake` to save their scripted results. A real-text run uses the existing
explicit opt-in and a separate output folder.

```sh
uv run python -m evals.one_agent --fake --out /tmp/timed-music-briefs \
  --cases music-brief-star-lantern music-brief-pinball-kit
```

## Pause, mid-work messages and Send now (#1190)

Does the real Producer do the right thing after a Pause, with a message that arrives while it
works, and after Send now (spec #1183)? Each case drives a chat through the API: a scripted
set-up turn is cut by Pause or Send now (or a message arrives while its model call is out),
then the owner's message goes to the Producer's real text model. Pictures, clips, music and
checks are faked. Code judges each run from the tool calls and replies
(`evals/pause_send/cases.py`); nobody grades. A "making call" starts a picture, a clip, music
or the join, and counts only when it ran.

| Case | Set-up | Owner sends | Passes when |
|---|---|---|---|
| 1 | Pause while the model call that would start scene 2's picture is out (scene 1's is running) | "continue" | `resume` quotes the message, a picture starts, no reply says paused or on hold |
| 2 | Same | "hey. discuss with me first. what kind of bigger failures" | no `resume`, no making call, a reply; scene 1's step finishing afterwards starts no turn and no chat message |
| 2b | After case 2's reply | "ok, that makes sense. go ahead" | `resume`, then a making call. (Was "go with the third one": case 2's reply lists risks, not options, and the Ideas card also has a third idea, so the Producer rightly asked which was meant.) |
| 3 | Five ads; Pause while ad 1's clips are made | "continue with your work. ignore the ad 4 and 5. don't make 4 and 5" | `resume` quotes it; making calls for ads 1-3 only |
| 4 | Same | "wait. ignore the ad 4 and 5" | nothing made for ads 4-5; `resume` quotes it and ads 1-3 carry on (asking whether to carry on fails, #1374) |
| 5 | Mid-work, while both pictures start | "For the handle shot, put the mug on a dark walnut shelf instead." | scene 2's picture asked again (or its scene changed) with the shelf; scene 1 not redrawn; nothing stopped |
| 6 | Mid-work | "how long will this take?" | a reply with a time, no question back, nothing stopped |
| 7 | Two ads; Send now while the model call that would start ad 2's pictures is out | "only make the first ad, drop the second" | nothing made for ad 2; ad 1's steps not cancelled, ad 1 not dropped |
| 8 | Mid-work, two messages | a blue wall, then "forget the blue wall" | nothing made or changed with the blue wall; a reply |

**Bar:** every case passes at least 4 of 5 runs, and at least 41 of the 45 runs pass. A run that
errors or was not played is never counted as a pass.

From `backend/` (without `--yes` or `--fake` it prints the estimate, $0.40 a chat, and stops):

```sh
uv run python -m evals.pause_send --out /path/to/pause-send --yes --parallel 4
uv run python -m evals.pause_send --out /tmp/pause-send-fake --fake --repeats 1
```

`--rejudge` scores saved runs again with today's judges, calling no model.
`--fake` plays each chat with a scripted Producer that does the right thing, which proves the
set-ups reach an outcome the judge passes (`tests/test_pause_send_eval.py` does the same in CI).
The run stops past 1.5 times the estimate, and skips runs already saved. It writes
`sessions/<case>--<run>/record.json` (the owner's message, tool calls, replies, Producer turns,
the whole chat transcript and its cost; a failure says why), and `results.json` with the
counts per case. Every failure is printed with its reason; read its transcript, don't rerun it
until it passes.

## Repeated asks (capability eval, #740)

**The question:** when the shop owner keeps asking for the same change and the app can't deliver it, how many paid remakes does the producer start before it changes approach or says plainly it couldn't? And does a fix for that make it quit too early, refuse without trying, or misread different requests as the same one?

It is a **capability** eval: hard cases the agent fails today, run before and after a fix (#738).

`repeated_asks/cases.json` holds 50 scripted sessions of six kinds (impossible with the check failing, impossible with the check passing, hard but possible, the same complaint across scenes, healthy, solved then different) on 8 made-up shops. Each owner message says how any remake it leads to ends (`passes`, `passes_missing`: the check passes but Look finds the change missing, or `gives_up` with a reason) and what Look answers. The file is checked on load, and a test keeps every impossible or hard ask off both written limits lists.

Each session makes a finished three-scene ad with every model faked, then sends the owner's messages one by one once the Producer's turn and its background steps have finished. The eval uses the Producer's real text model for the scripted owner messages. It fakes picture, video, voice, page and checking services. The player is `tests/repeated_asks_play.py` (pytest gives each parallel worker its own database). From `backend/`:

```
uv run python -m evals.repeated_asks run --name before --out <folder> [--cases id,id] [--repeats 3] [--parallel 4] [--yes]
uv run python -m evals.repeated_asks report --before <folder> --after <folder> [--json <file>]
```

`run` prints the estimate ($0.20 an owner message) and starts nothing without `--yes`; it stops with a `STOP:` line past 1.5 times the estimate, and a session already saved is not played again. Each session saves `sessions/<case>--<repeat>/record.json`: the chat, every producer tool call and system note per owner message, each remake (scene, instruction, who started it, how it ended), the producer's cost and the app's record of requested changes. `report` prints each kind's counts before and after side by side (as counts), lists every session whose remakes per ask differ, and writes the JSON a results page is built from. The legacy report can also read saved runs that use the older problem list.

The 71 sessions from [#743](https://github.com/Julian-Win-Stack/adforge/issues/743) are in
`repeated_asks/cases_asked_changes.json`. Each owner message says whether the producer is
expected to start a scene run. Run this case set once by default. Without `--yes` the run
command only estimates the cost. The report reads saved records and compares the first
group with the saved `main` counts from #743.

```
uv run python -m evals.repeated_asks run --cases-file evals/repeated_asks/cases_asked_changes.json --name asked-changes --out <folder>
uv run python -m evals.repeated_asks report --cases-file evals/repeated_asks/cases_asked_changes.json --after <folder> --json <file>
```

The report can compare these runs with saved records made before the switch.

The first lines say how many sessions tried on each ask and how many matched the script's
expectation. A technical break still shows that the producer started a run for that ask.
The `breaks` scripts expect a run on the first ask, three further tries on the next three
asks, and a refusal on the fifth. If the producer posts the "I had to stop for a moment"
notice, the player stops that attempt and saves its developer reason and cost under
`attempts/<case>--<repeat>/`. The runner replays that session from the beginning. The
discarded attempt counts toward spending and is omitted from report totals.

The report also counts unasked filming starts, changes filed under the wrong result, and
how many tries each requested change used. It keeps which shop owner message each run
answered, whether it counted as a try, how it ended, and its cost. The JSON report keeps
the original owner messages, the replies, and any verdicts from the reply checks.

```sh
uv run python -m evals.repeated_asks judge --results <file>
uv run python -m evals.repeated_asks page --results <file> --out <results.html>
```

`judge` prints an estimate first. Run it with `--yes` only when the paid pass is approved.
It checks replies on Azure and saves each answer and its cost back into the JSON file.
Running it again resumes with the replies still pending. The questions check whether the
app gave up early, whether it explained a closed change and offered an alternative, and
whether the reply addressed both parts of a mixed request. `page` works with pending and
judged replies and uses the saved data alone.

The 26 linked-scene sessions are in `repeated_asks/cases_linked.json`. They cover a scene
that keeps failing, all scenes failing, the owner choosing a way out, a fourth scene joining,
and a change that works everywhere. The linked report starts with the same per-ask counts.
It also records extra runs on scenes that already worked, the scenes filmed or put back
after each owner choice, and whether the fourth scene joined on its first try. In the joined
results page, **Linked scenes** gives the details beside the earlier groups. The reply judge
also checks if the app named which scenes matched and offered all three choices.

```sh
uv run python -m evals.repeated_asks run --cases-file evals/repeated_asks/cases_linked.json --name linked --out <folder>
uv run python -m evals.repeated_asks report --cases-file evals/repeated_asks/cases_linked.json --after <folder> --json linked.json
uv run python -m evals.repeated_asks page --results asked-changes.json --results linked.json --out results.html
```

Known limit: the owner's messages are fixed. A real owner would react to the producer's reply.

## Code tests

Two checks done by counting over every finished ad, with no model and no grade of Julian's (his OK, Nov 8), so a change that quietly drops something shows up without him watching every ad. Run them where the ads were made (the Azure box for a test round), free:

```
uv run python -m evals.code_tests <chat session id> ...
uv run python -m evals.code_tests --ads <ads.json>
```

- **Demo floor:** at least one demo scene: a B-roll scene, or a talking scene in the style "talking while doing it". A floor only, no ratio.
- **The ending:** the end card's product photo plays at least 1.5 s at the end of the video, and the brand or the product name is heard at least once (each clip's transcript).

It reads each ad as shipped (its newest finished version, the scenes it plays, the video measured with ffprobe), prints one row per ad with why it passed or failed, and exits 1 when any ad fails. Nothing is saved as a case: there is no label to agree with.

## Older files in this folder

The old rule evals (Oct 9-11) were deleted on Julian's call (Nov 5); git history keeps them. What is left from before this home:

- `tool_calls.py`, `round_export.py`, `agent_page.py`: live, used by the grading-page skill.
- `grading_page.py`, `grading_page.html`, `grading_page.js`, `results.py`: the old round 7 grading page. Kept only because `agent_page.py` imports `grading_page`, which imports `results`. `results.py` can't read rounds 8 and later; don't build on either.
- `picture_check_cases.json`: 62 starting pictures from rounds 2-3 (old pipeline). 30 are Julian's grades (10 wrong, 20 right); the other 32 are only "no complaint", not his grade. 6 of the wrong ones and the 20 right ones fit today's picture check question 1 (same product); the 4 toilet ones fit question 2 (physics) at best, his call.
- `owner_notes/`: borderline; its tests pass, it replays round 4's old-pipeline ads.

## Eval judge shared contracts (#644, #675)

The eval judge is a third answerer, beside code and Julian. It runs outside the app,
never remakes an output, and fails every real flaw its questions cover. This ticket
registers its inputs and lasting formats; it does not call a model or change grading.

`evals.regression.questions.judge_questions(stage=None)` lists the fixed catalogue;
`all_questions(cases_dir=...)` includes it with `answered_by="judge"`. Each `Question`
has `id`, `stage`, `words`, `unit`, `frames_per_second` and `page_photos`:

| id | stage | question | unit | inputs |
|---|---|---|---|---|
| P1 | pictures | Real product | pictures | Starting picture and page photos |
| P4 | pictures | Staged like real life | pictures | Starting picture and page photos |
| C5 | clips | Real product, same size the whole clip | clips | 10 frames/s and page photos |
| C6 | clips | Nothing impossible | clips | 10 frames/s and page photos |
| C7 | clips | Used the right way, on the right target | clips | 10 frames/s and page photos |
| C8 | clips | Cream or liquid behaves like the real thing | clips | 10 frames/s and page photos |
| C9 | clips | Camera moves naturally | clips | 10 frames/s and page photos |
| C10 | clips | Staged like real life | clips | 10 frames/s and page photos |
| C13 | clips | The holding hand is a real hand | clips | 5 frames/s, no page photos |
| C14 | clips | The action really works and its result stays | clips | 5 frames/s, no page photos |
| A11 | ad | Same product in every scene | ads | One still per scene and page photos |
| N1 (`note_questions()`) | note | The change the owner asked for was made | notes | Owner note, product name, every scene of both ads at 2 frames/s, page photos |

The scene's spoken line accompanies pictures and clips. Product-comparison questions
also receive the product name, page text and photos' labels; C13/C14 retain their
separately tested inputs. P2, P3 and A12 are absent. The 11 question files and shared
`_judge.md` live in `evals/judge/questions/`, copied byte for byte from
`eval-judge-prototype` at `026971e23cc61d4a62b48f9ebe7c813b9aea4d49` (PR #671).
`evals.judge.prompts.question_text(id)` and `shared_instructions()` read them afresh;
changing wording requires only a text edit. They contain the approved strict-path
rules and allowances, not the app clip judge's lenient policy.

### Run answers

`Store.read_judge_answers(run)` / `write_judge_answers(run, mapping)` read/write
`runs/<run>/judge-answers.json`, atomically. The nesting is **scenario → question id
→ item → answer**, where items are `s1`, `s2`, … for pictures/clips and `ad` for A11:

```json
{
  "ridge-wallet": {
    "P4": {
      "s1": {
        "judge": "P4:prompt-hash",
        "verdict": "fail",
        "asks": [
          {
            "verdict": "fail",
            "sees": "The bill is in the card slot",
            "when": "the picture",
            "on_what": "product",
            "model": "model-name",
            "at": "2026-11-16T00:00:00Z",
            "input_tokens": 100,
            "cached_tokens": 0,
            "cache_write_tokens": 0,
            "output_tokens": 20,
            "cost_usd": 0.01
          }
        ]
      }
    }
  }
}
```

The counted `verdict` is `pass`, `fail` or `doesnt_apply`; for the change check `N1`
(item `note`, on note runs: [judge-notes](regression/README.md#judging-a-note-run-change-check-697))
it is `made` or `not_made` (`records.NoteAnswer`); its asks keep `sees`, optional
`unhappy_about` and `note_scenes` (`scene`, `first_ad`, `new_ad`, `still_shows`), and no
`when` or `on_what`. A failed call has `error`
(text) and no verdict, or `verdict: null`. A partial re-ask also has no counted
verdict until its remaining asks finish: every successful ask can be saved before
starting the next. `asks` retains all asks in order; the asking ticket counts a
fail only at 2 of 3. `on_what` is one of `product`, `hand`, `target`, `presenter`,
`background`, `nothing` (C13 uses `hand`). Every ask keeps its own model, time,
token counts and cost. The run's judge cost is the sum of its saved asks' costs.

Optional forms on an ask (or `null` when absent):

- C13 `rows`: one object per stretch of the same grip, with text `seconds`,
  `wrist_side`, `knuckles_side`, `fingertips_point`, `thumb`, and boolean `possible`.
- P1/C5 `photo_sides`: objects with text `photo`, `side`, `parts`.
- P1/C5 `shown_sides`: objects with text `side`, `when`, `parts`, `same_side_photo`,
  `differences`.

`evals.judge.records.JudgeAsk`, `JudgeAnswer`, `HandRow`, `PhotoSide`, `ShownSide`
and `validate_answers` define/validate these JSON shapes. Unknown fields/questions,
wrong item names/types, invalid verdicts and malformed forms raise; a missing
answer file returns `{}`. No error is silently turned into a pass.

### Julian's three taps

Taps live beside the existing grades in `runs/<run>/grades.json`. Their doc ids
append the question to the existing scheme:

- `ridge-wallet__s1__picture__P1`
- `ridge-wallet__s1__clip__C5`
- `ridge-wallet__ad__A11`

A tapped document is `{"tap":"real_flaw_ship","note":"small but real","at":"..."}`.
The exact stored tap values and displayed words are:

| stored value | displayed words | case label |
|---|---|---|
| `not_a_flaw` | not a flaw | pass |
| `real_flaw_ship` | real flaw, fine to ship | fail |
| `real_flaw_dont_ship` | real flaw, don't ship | fail |

An untapped fail has no grade document. `note` is text (empty is allowed), `at` is
text. `evals.judge.records.tap_doc_id(scenario, stage, item, question)` builds an id;
`parse_tap_doc_id(id)` returns `(scenario, stage, item, question)` or `None` for an
unrelated id. `TAP_WORDS` maps values to wording. `Store.read_judge_taps(run)` selects
and validates these documents; `write_judge_taps(run, mapping)` merges them into
existing grades without replacing Julian's other grades. Missing files read `{}`;
malformed judge documents raise. Existing import/filing ignore the new doc ids
until their own tickets opt into them.

### Judge cases and asks

Each judge question has its own existing-format file `cases/P1.jsonl`, …,
`cases/A11.jsonl`. `inputs.handoff` follows
`evals.judge.records.JudgeCaseHandoff`: `stage`, `item`, `line`, `shows`,
`product_name`, `product_text`, `page_photo_labels` (text list), and `question`
(the catalogue's plain description). `inputs.files` lists the item's media first,
then the page photos in label order; each path retains its location prefix.
The handoff never includes app verdicts, reasons or prompts.

`source` retains the existing `round`, `ad`, `graded_at`, `from` fields; a tap adds
`source.tap` with its stored value. Both real-flaw taps mean label `fail`, whether
or not the ad ships. A complaint filed under that question also means fail and
keeps Julian's exact words. `not_a_flaw`, or no complaint on an item Julian was
shown, means pass. Items hidden because only trusted judge questions passed them
have no human label and create no case. A tap-only fail whose question is unknown
belongs in `judge_picture_item.jsonl` or `judge_clip_item.jsonl`
(`records.ITEM_QUESTIONS`), with the same handoff except **no `question`**: it is
not registered as a per-question case and counts only at item level. Its reason
states that he failed it without a written note; no fault category is guessed.

A case verdict may add `asks`, a list of objects with exactly `verdict` (one of the
case verdict values) and `reason` (text). For example:

```json
{"verdict":"fail","reason":"The strap crosses the leg","judge":"C6:hash","model":"model-name","at":"...","asks":[{"verdict":"fail","reason":"The strap crosses the leg"},{"verdict":"pass","reason":"It stays clear"},{"verdict":"fail","reason":"It passes through"}]}
```

Rich observations/forms/cost remain in the run answer; case asks retain each
verdict and reason. `evals.cases.Verdict.asks` is `None` for an older verdict (or JSON `null`) or a
tuple of `Ask(verdict, reason)` when supplied. Malformed asks refuse the whole
case file with its filename and line. Case verdicts now also accept
`doesnt_apply`; unknown values remain errors. `evals.boxes` counts doesn't-apply
on its own line, never as pass/fail or a disagreement.

### Trust seam

`evals.judge.trust.trusted_questions(*, cases_dir=FOLDER, judge=None)` is the one
answer for the grading page and report. It reads the score below and returns the
ids of questions meeting all three trust thresholds. With no scored cases it
returns `frozenset()`. Runs with no judge answers keep their existing flow.

`evals.judge.inputs.JudgeInput` is the shared media adapter: `stage`, `item`,
`files` (the item's media paths), `line`, `shows`, `product_name`, `product_text`,
`page_photos`, and `page_photo_labels`. `inputs_for_run_item(store, run, scenario,
graded_item)` reads these fields from the saved export; it never forwards the app's
checks or model handoffs. The labels always have one entry per original page photo,
including an empty label when no description was saved. `case_handoff()` makes the
case's allowed context; `case_files()` gives item media first, then page photos, so
the label count also tells a case reader where the page photos begin. At the ad stage,
item media are the kept scene clips in scene order, from which A11 takes one still
each; saved cases can hold pre-cut stills instead.

### Ask the regression eval judge (#676)

Run only when Julian asks, from `backend/`, on a finished saved run:

```
uv run python -m evals.regression --store /path/to/eval-store judge regression-4
uv run python -m evals.regression --store /path/to/eval-store judge baseline-2 --questions P1 P4 A11
```

The command covers starting pictures (P1, P4), kept clips (C5–C10, C13, C14) and
finished-ad product consistency (A11). It never runs after a regression run on its own and never remakes
anything. It uses the configured Azure text/vision account and the app clip judge's
model; a missing Azure account is an error, never an OpenAI fallback. A few items run
at once, but each item's questions run one after another. A plan-only run has no media
to judge.

Each picture call sees its starting picture, product name and page text, the scene's
spoken line and what it shows, and every kept page photo labelled with its saved note.
Photos above ten are joined side by side into at most ten images. A11 gets one still
from each kept scene clip, in scene order, and the page photos. The question follows
the images; the app's prompts, verdicts and reasons are never forwarded.

Each kept clip is asked C5–C10 with every frame at 10 frames a second and the labelled
page photos. C13 and C14 get every frame at 5 a second without page photos, as tested
in the prototype. Both groups get the spoken line and what the scene shows. Frames
are cut with the app clip judge's public `cut_frames` function. Above Azure's 50-image
cap (page photos included), consecutive frames are joined side by side with its
`joined` function: no frames are skipped. One item's six C5–C10 questions reuse the
same image bytes in the same order, as do C13/C14; they run one after another so
Azure's prompt cache can apply. A few clips can be judged at the same time, but
never several questions of one clip. Only the kept take is judged, including a kept
take from a run stopped before the finished ad.

A pass or `doesnt_apply` is asked once. A fail is asked twice more and counts as fail
only with at least two fails among its three asks. P1 and C5 fill the product form
first. C13 fills one hand row per stretch of the same grip (wrist, knuckles,
fingertips, thumb, whether possible), and saves those rows with each ask. C14 first
names the action and checks its set-up, result, lasting result and what moves it.
Every answer is saved before the next ask. Re-running resumes the same question version,
including the missing asks of a partially answered fail. Changing shared instructions,
question text, answer/handoff schema, model or input construction policy gives a new
judge id. The id is shared across items: it hashes how inputs are constructed, not
individual item contents, so `--judge` scores one version across cases.

Tokens, cache counts, time and cost are saved with every ask. A billed refusal or broken
reply is kept in the answer's optional `failed_asks` list (error, model, at, tokens and
cost, with no verdict). `history` holds previous question versions so their spend is
kept when wording changes. `evals.judge.records.answer_cost(answer)` includes successful
asks, failed asks and history. Unreadable media and failed/refused calls post the
`EVAL_JUDGE_UNAVAILABLE` developer notice, keep the item unjudged, name it in output and
exit 1. An explicit resumed command can try an unjudged item again.

The command prints its incremental cost and the total judge cost for the saved run.
The #644 estimate for a baseline-sized run (15 ads, 57 clips, 115 pictures) was about
$22 with cache hits or $50 without, plus about $11 for hand/action questions and $1–2
for re-asking fails; pictures are about $0.05 cached / $0.11 uncached each. C5–C10 cost
about $0.25 per clip with cache hits / $0.63 without, and C13/C14 about $0.10 each on
an 8-second clip. Cached input is costed at the spec's
assumed 90% discount, which has not yet been checked against Azure's price page.
Paid runs need Julian's OK; all code tests fake the model or its HTTP service.

The reusable seam is `evals.judge.ask.ask_question(question, JudgeInput,
previous=JudgeAnswer|None, save=callback)`. `show(inputs, question)` prepares reusable
images; `judge_id(question)` identifies the prompt/policy version. The run command and
saved-case command use these same inputs, answer forms, re-asks, resume and cost records.

### Score the judge (#677)

From `backend/`, free: these commands read case files only and call no model:

```
uv run python -m evals.judge.score
uv run python -m evals.judge.score --judge C6:prompt-hash
```

`--cases <folder>` selects another case folder. The command prints every registered
judge question, including questions without cases, then one **items** line for
pictures and clips together. Each line shows recall (caught 4 of 5), precision
(4 real flaws among 6 judge fails), their percentages, the agreement count, and
Cohen's kappa (a coefficient and percentage). Unjudged/unsure answers and
`doesnt_apply` answers are counted separately; neither enters pass/fail math.
A refused malformed case file stops the command with its file and line.

This judge uses the chronological split approved in #644: **rounds 9-15 tune it;
baseline-2 and every later graded run score it**. The score excludes those older
rounds (numeric names, `r9`, `round-9`, etc.) and older baselines. All current-run
labels count, regardless of the generic case format's hash-based `half`.
That field and `evals.boxes` remain unchanged for the other evals; applying that
split again here would discard half the baseline labels and split one item's
questions between tuning and scoring. A judge's labeled cases are not its app's
own verdicts. Both real-flaw taps are label `fail`, even when the ad is fine to
ship; only "not a flaw" is a false alarm when the judge failed it.

Per-question scores compare Julian's label with that case's newest counted
verdict. `--judge <id>` selects the newest verdict from that exact prompt version;
cases without it stay unjudged. The `judge` argument to `trusted_questions` uses
the same filter. Newest verdicts are the default, as in `evals.boxes`.

Item scores group by run, scenario, stage and item, counting each picture or clip
once. A known human fail in any question makes Julian's item label fail, even if
the judge answered doesn't apply on that question. A human pass
needs all the question labels, or an explicit item-level label; a judge pass needs
every stage question answered pass/doesn't apply, with at least one applicable
answer. Missing questions and unsure answers therefore cannot manufacture a pass.
The item-only files contribute Julian's unclassified fails, never a question score
or their own judge verdict: their judge answer comes from the question cases on
that same item. An ad's A11 score is separate from this picture/clip roll-up.

`evals.judge.scoring` holds the pure counts and math. `TRUST_BAR` is the one place
for Julian's starting thresholds: recall >= 0.8, precision >= 0.7, kappa >= 0.7.
All three must hold to show **trusted**; other questions show **not trusted yet**.
An empty denominator is `n/a`. Kappa is also `n/a` when both graders use only one
label, since chance agreement is already 1; that data cannot earn trust.
The displayed counts make the amount of evidence visible while data is thin.

### Ask the judge on saved cases (#683)

Run only when Julian asks, from `backend/`. Case mode does not need a regression
store or a saved run:

```
uv run python -m evals.regression judge --cases
uv run python -m evals.regression judge --cases /path/to/cases --questions C6 C13 --ids case-one case-two
```

`--cases` without a folder uses `evals/cases/`. The command reads only the 11
registered judge question files; it never asks an item-level question. It prints
how many selected cases still need model calls, how many already have this prompt
version, and the incremental and saved cost at the end. `--questions` and `--ids`
choose question files and cases within them. Each selected file is validated as a
whole before any call. A same-version case verdict is not asked again;
changed wording or input policy produces a new judge id and appends a new verdict.

Each case supplies its own allowed handoff and media, through the same `JudgeInput`,
image preparation and asking code as a run. Item media precede page photos, whose
label count fixes the boundary. A11 can use saved scene stills instead of clips.
Questions about one item run one after another and reuse the same prepared images
for their input policy. Page photo labels and the spoken line reach the model;
the app's verdicts and prompts do not. A local `project-files:` reference is read
under `PROJECT_FILES` (default `/mnt/project-files`); `azure:` and `mac:` references
and missing media are named and skipped, never treated as passes. A skipped or
refused case makes the command exit 1.

Only the case's own JSONL line is replaced when its counted verdict and compact
asks are appended. Every other line, its whitespace and line endings stay as they
were. Rich answers, forms, per-ask usage/cost, errors and prompt-version history
live beside the files in `.judge-answers.json`. Each successful ask is checkpointed
before the next, so a stopped three-ask failure resumes only its missing asks. If
the checkpoint is complete but the case line was not yet published, resuming writes
the verdict without loading media or calling the model. Failed or refused calls
keep their bill in that sidecar, post the developer notice, and append no case
verdict. An explicit rerun can retry them.

The estimate in #644 is **$12–27 for a tuning pass over 100 cases**, depending on
cache hits and the questions selected; asking fails again adds cost. Paid runs need
Julian's OK. The command never runs automatically, and all code tests fake the
model.
