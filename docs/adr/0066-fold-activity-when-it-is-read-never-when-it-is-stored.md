# Fold Activity when it is read, never when it is stored

Asked for by Julian on Dec 26, 2026: "record literally all the useful information and data and the
user's actions, and then in the app I want to see everything very clearly, for a developer."
[Spec #2138](https://github.com/Julian-Win-Stack/adforge/issues/2138).

## What we saw

Nobody could say whether a shop had watched its finished ad. A clip that replayed from the page's own
saved copy left no row, three presses on a loading video left one, 81 of 136 visits were tab switches
of 0 to 5 seconds, and one failing call filled an account with 483 equal rows. Scrolling, page loads,
errors, lost connections, failed sign-ins and everything before signing in were not kept at all.

## What we decided

- **Keep each thing as it happened, one row each.** A row grows only while the same thing goes on (a
  play, a failing call), and only forward.
- **Join rows only in the answer.** A press and the play it began, a tab hidden and shown again, the
  same press ten times: one line for the reader (`backend/activity/folding.py`), with the stored rows
  inside it. `?raw=1` shows them unjoined.
- **Never keep what was typed, copied or picked.** A text box gives a count of characters, a password
  box not even that; copied text a count; a file its kind and size, never its name. Another site is only
  its host, an address's query only its keys, a link's token is cut out, and no IP address is kept. Screen
  recordings mask every text box and say "a file" for a picked file's name.
- **Nothing recorded may touch the app.** Every listener swallows its own failure, and what could not be
  sent waits in the browser for the next page.

## What we turned down

- **Joining before storing.** It is smaller, but a wrong rule would lose what happened for good. Read
  time rules can change, and old rows read better the same day.
- **An outside analytics tool.** It would send shops' data to another company, and could not name a
  scene, an ad or a version.
- **Keeping the words typed and not sent.** They would say more about a shop, but nobody expects a
  box to be read before Send.

## What would change our mind

A shop with so many rows that its page is slow to read. Then fold older sittings once, beside the rows.

## What it changes in the app

`backend/activity/` (`recording.py`, `reported.py` write; `timeline.py`, `folding.py`, `sittings.py`,
`videos.py`, `words.py` read), `frontend/src/page*.ts`, `screenKeeper.ts` and `PersonTimeline.tsx`.
