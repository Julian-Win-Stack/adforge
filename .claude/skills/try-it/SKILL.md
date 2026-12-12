---
name: try-it
description: "Quick throwaway try of a change to how ads are made, checked free first, then on a small paid run, before a proper build."
disable-model-invocation: true
---

# Try it

A try answers one question fast: does this change make better ads? It is throwaway code. A good result is rebuilt properly with `implement`; the try itself is never merged.

## 1. Plan in plain words, get one yes

Before any code, post Julian one short plan:

- **The question** the try answers, and what a good result looks like.
- **Each rule, with what it takes away.** Every rule removes something: "send only what the scene needs" drops the front photo; "show contents only when the line names them" lets the planner hide them. Say both sides. Never add a rule of your own he didn't ask for; if one seems needed, it goes in the plan as a question.
- **Each kind of clip touched:** what it shows (product, its parts or contents, a person, the place) and where each thing's picture comes from. A thing with no source is a gap; name it now, not after the run.
- **The cheapest test that answers the question**, its cost, and a cap. Levels, cheapest first (commands in `docs/fast-tests.md`): (1) one step on saved chats, `bench_resend` or `bench_redo`; (2) from the Ideas card with filming off, `bench_continue`, for what the Producer is told; (3) one full ad, only at the end, to confirm motion. Move up a level only when the one below cannot answer.

His yes covers the whole try: build, free run, the paid run up to the cap, and the fixes in between. Don't ask again for anything inside it.

## 2. Build fast

- A throwaway branch from latest `main`. Push it; no PR, never merge.
- No new tests, no code review, no `implement`. Change the code directly.
- Box-only patches (an env switch that stops early, the busy-check off) are code too: they go through step 3.

## 3. Free run first, never skipped

"No tests" means no new tests. It never means "run it for the first time on paid ads."

1. Run the existing tests of every file you touched (`uv run pytest -q -n auto --dist worksteal tests/test_x.py ...`) and fix what breaks. Search for other code that checks what you changed (an old rule that only allows a field in one slot breaks silently).
2. Run one faked ad through the chat on the changed path, every paid service faked (the fakes in `backend/tests/conftest.py`; `tests/test_broll_sent_list_end_to_end.py` is the pattern). Print what each scene would send or make.
3. Read that output scene by scene against the plan's "what it shows" list. Every thing has a picture? No empty slot, no missing product, no photo used for the wrong job? Fix and rerun until it is clean.
4. A new model call gets one real, cents-level try on saved pictures (`backend/bench/new_steps.py`) before any paid chat: a faked answer can't show what the real model says.
5. Redo the changed step on a saved chat (`bench_resend` or `bench_redo`) against what the app does today: a `bench_resend` with no edit, or a `bench_redo` on `main`, never a hand-written "before". At least 5 tries a side for pictures; the picture model draws a new picture each time.

Start every test chat (free or paid) only with `scripts/ad-runs/start_chat.py`: it puts the chat under Julian's account and starts the answerer that answers every card and question, so the agent never waits on a person. Never start one by hand.

## 4. Paid run, on its own

- **Climb the levels.** `bench_continue` or a full ad comes only after the lower levels answered what they can.
- **Approved means no re-asks.** On a crash: find the cause, fix, free run again, retry, within the cap. Fallback reds are findings: log them for the report and keep going. Hold only on a real break: the same failure on 3+ ads, a service down, the cap reached. Then say so in one line.
- **Never sit on a permission card.** Reuse an open Remote Control session. If a new one needs his tap, ask once, then keep doing free work (read code, prepare the report) while you wait.
- **Fast:** start ads in parallel within `docs/rate-limits.md`.
- **Say at once when anything stops,** in one line, with what restarts it. Never say "running" or "resuming" before you have checked it is. A "stop" from him applies only to what it was said about; if it could reach the box by mistake, tell the box right away that the run goes on.
- **Only what was asked.** No extra runs, no extra steps, no unasked checks.
- Report the cost when done.

## 5. Report in the chat first

- Results go to Julian in the chat, in plain words: what was tried, what came out, where to open the ads. No page unless he asks for one (Julian, Dec 11 2026).
- When he asks for a page: one page with everything per scene: every picture sent and its job, failed tries, videos, the plan, the prompt, warnings, and an auto-saving notes box. Not a summary. Check it scene by scene yourself before you send it.
- Name the gaps you see. Only Julian grades.
- When he has written notes, read them before anything else. His notes are ground truth.
- **Root cause = the earliest cause.** Ask why until you reach the first wrong decision (often your own build or a rule). A missing fallback is rarely the cause; a fallback only hides it.

## 6. Hand off

- A handoff file in `/mnt/project-files/handoffs/<topic>/`: branch and commits, box state and how to restore it, cost, results (and the page, if he asked for one), his notes, what's open.
- Restore the box when nothing runs.
- Good result: a plain-words spec of what worked, then a proper build with `implement` (tests, review, PR).
