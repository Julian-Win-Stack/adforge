# The deploy check: a robot user

Plays someone using the app until you stop it, and counts every request that failed. Run it around a deploy: "nobody notices a deploy" is then a number (spec #2062).

It runs from a laptop or a cloud coding container with only the machine's address and key. Nothing is installed on the machine. How to get the key: `docs/azure.md`, "Reading a test machine from elsewhere".

## Run it around a deploy

1. Pick a **staff chat made only for testing, with a finished video**. The robot may make a shared link for it, which would show on Activity as sent to that shop. It refuses a chat a shop owns and one staff made for a shop. It can't tell when a chat fits two shops, or when its link was emailed to a shop from elsewhere, so never pick one that was sent to anybody.
2. Start it, with a new run folder outside the repo:

   ```sh
   export ADFORGE_API=https://<SITE_ADDRESS> ADFORGE_MACHINE_KEY=<that machine's key>
   uv run --no-project --with playwright python scripts/deploy-check/robot.py <run-dir> --chat <chat id>
   ```

   On a laptop, once before: `uv run --no-project --with playwright playwright install chromium`. A cloud container's own browser is used by itself.
3. Let it run a minute with 0 failures. A failure now is the machine's or your connection's, not the deploy's.
4. Mark the deploy's start, deploy, and mark its end, each from another terminal:

   ```sh
   python3 scripts/deploy-check/robot.py <run-dir> --mark "deploy starts"
   ```
5. Keep it running **6 minutes after the switch**: an open tab asks for a new version every 5.
6. Stop it with Ctrl-C (or `kill -INT`, `kill -TERM`). An upload under way is finished first, because it may be the one that spans the switch. A second Ctrl-C cuts it off.

| Option | What it does |
|---|---|
| `--read-only` | No note, no upload, no chat of its own: for a machine where no test chat should be written. The chat's video must be shared already |
| `--touch` | Counts as a person using the app (a call every 20 s, as a page in use makes). **Leave it off on a machine under the 5-quiet-minutes rule: it holds every deploy there back** until `DEPLOY_WAIT_MINUTES` is over. It is for testing that a deploy does wait |
| `--upload-mb 300 --upload-seconds 180` | The size of each upload and how long it takes |
| `--no-browser` | Leaves the two browser tabs out |

**On the live machine** it uses a staff test chat only (spec #2062), and never `--touch`. Without `--read-only` it writes only to an empty chat of its own, and that is the mode for the first live deploy of each ship, because only it proves an upload survives the switch. Add `--read-only` for any other look at live.

## Read the result

It prints one line for each failure as it happens, and at the end: requests made, failures, the slowest request, when the open tab moved to a new version, and every failure with its time among your marks. All times are UTC. `<run-dir>/result.json` holds the same and every single request; `<run-dir>/record.jsonl` is written as it goes, so a killed robot leaves it.

**Pass = `FAILURES: 0`, no `NOT CHECKED` line, and at least one upload that arrived whole and spanned the switch.** It exits 0 with no failure, 1 with one (or with a part that never ran), 2 when it couldn't start.

A failure is:

- no answer, or one cut off before its end;
- any 5xx, and any other answer than the expected one (a 4xx, a video piece of the wrong bytes, the page in place of a file);
- a request over 5 s (`SLOWEST_SECONDS` in `record.py`), the upload excepted;
- a video that stands still for over 5 s (`LONGEST_STALL_SECONDS`);
- an upload that didn't arrive whole;
- an open chat tab that moved to the new version and, 10 s later (`CHAT_BACK_SECONDS` in `browser.py`), isn't showing the chat it had open. Expected once on each machine: the version the tab moves from is the one that keeps the chat, so the deploy that first brings this (#2077) still loses it;
- a browser tab that crashed (a new one takes its place), or a browser that stopped answering, which is counted when you stop the robot.

Errors in the browser's console are listed and not counted. A tab that hasn't moved to the new version is said in words and not counted.

## What it does

| Part | What |
|---|---|
| `page` | Loads the page, the files it names and `/version.json`, every second |
| `chat` | Asks for the chat's news every 2 s, as the chat page does |
| `note` | Saves a staff note every 3 s and checks the answer has it |
| `media video`, `shared video` | Play the chat's finished video by byte ranges, as fast as a viewer watches, over `/media/` (signed in) and the shared link |
| `upload` | One upload after another, each 300 MB over 3 minutes |
| `chat tab`, `video tab` | Real browser tabs: the chat stays open; the shared video's page is opened, watched to its end and opened again |

## What it never does

It starts no agent, sends no email and spends nothing. Each was checked in the code it calls:

- **It writes only to an empty chat it makes itself** ("Deploy check (robot)"), hidden again when it stops. In the chat you give it, it only makes a shared link when there is none.
- **The note** is `PUT /api/sessions/<id>/notes/` with text and no status (`backend/chat/notes.py:session_note`). It saves one row that only staff read. Only a status reaches the outreach code.
- **The upload is never kept.** A message the app keeps always starts the agent (`backend/chat/api.py:_send`), so the robot sends files of a type the app refuses, which it does after reading the whole request and before saving anything (`SendSerializer`). The last few bytes sent are a second tiny file with a new random name. Only an app that read the upload to its end can name it, and the robot counts any other refusal as a failure. **Not covered:** the copy from the temporary file to the media folder, which the app makes within the same request.
- **The browser only reads.** Every other call of the page is answered inside the browser, because a shared page's report of a play emails staff (`backend/activity/watch_mail.py`). It opens the shared page about 3 times a minute, always with the viewer id `deploy-check-robot`, which the app takes for staff's, so none of its opens is recorded or shown on Activity (`backend/activity/staff_looks.py`). **Not covered:** recording an open and reading a viewer's earlier answer, which the app skips for the robot, so a shop's page could fail there while the robot's opens.
- The machine key goes only to the machine, over https, and neither it nor a shared link's code is written to the record.

Its tests, with a fake machine: `backend/tests/test_deploy_check.py`.
