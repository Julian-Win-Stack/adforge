# The clip judge asks each check once

The clip judge used to ask SIDES and MOTION 3 times each and fail a check on 2 failing answers;
since round 5 a small text call (the same-fault vote, PR #186) also had to agree that two failing
MOTION answers named the same fault. On round 6's stored answers ($0, no new calls) one ask alone
matched Julian's grades as often as the vote did:

| Judge | Clips | Matches Julian | Wrong fails | Missed fails |
|---|---|---|---|---|
| 3 asks + vote | 43 | 29 | 9 | 5 |
| any single ask (average) | 42.3 | 28.0 | 9.0 | 5.3 |

On 35 of 43 clips every single ask gave the vote's verdict, and 10 of the vote's 14 errors were made
by all 3 asks alike. The judge's errors are its bar (what counts as a fault), not noise a vote evens
out, so the vote paid 3 times for the same answer. Julian, 2026-10-22 21:09: "drop the vote"
(`runs/gemini-judge-test/one-ask-vs-vote.md`).

Now each check is asked once (`clip_judge.ASKS = 1`) and fails when its answer fails it. The
same-fault call is gone. At that time a clip fix's check, the clip judge's MOTION ask plus one
question about the owner's change, was settled by that one answer. That check was removed
in #693 (see below).

## Consequences

- The judge costs a third of what it did: 2 asks per clip instead of 6, plus no same-fault call.
- An ask the safety filter blocks or that can't be read leaves its check unchecked (no usable
  answer); the clip is kept and the owner is told, as before.
- Rulings made while each check was asked 3 times stay on old clips and are still read the way
  they were made: an answer the vote outvoted is never handed to the fixing agent or shown.
- The start-picture check (`picture_check`, 3 asks failing on 2) and a picture fix's check are
  unchanged: no evidence was measured for them.

## Pass-through check (#651, Nov 14 2026)

PRODUCT and PASS_THROUGH now settle a clip's verdict: either failing fails it, either unsure
leaves it unsure when neither fails, and both must pass. PASS_THROUGH is asked once, on the
current clip's 5-frames-a-second pictures and the scene's order only. Its fault sentence and
seconds go to the remake. This
replaces the before-filming move check: a planned move can be fine while H3 invents a
pass-through. Old rulings keep their original checks and verdicts.

## Owner-note remakes use the same checks (#693, Nov 16 2026)

The owner-change question and its clip description call are removed. The only graded case
(Manscaped, #684) failed four clips Julian passed because one scene could not establish a
change spanning two scenes; no graded case shows the check catching an unmade change.
Every first clip and remake now uses PRODUCT and PASS_THROUGH alone, with no old-clip frames.
The scene agent still sees the new clip's frames and the judge's words and decides whether
the note is done. Stored fix-check verdicts remain readable and copyable but never fail a
new or resumed try. Revisit only if an owner-note eval supplies graded unmade changes.

## A turn to an unseen side is a flag, not a verdict (Dec 31 2026)

A third question, TURN, is asked beside the two on every clip, for every product: did the product,
or the body wearing or holding it, turn to a side the video model's own pictures don't show, and at
which second is that first clear? The video model makes such a side up, so the product there can be
wrong, and it can also be fine. So a yes changes no verdict. The Producer gets the second, what
turned and one enlarged picture, and decides: keep the clip, keep the seconds before the turn, or
film again with a changed action. Julian chose this over a fail so that the question's mistakes
don't need edge cases in code. An unanswered question leaves no flag and no notice.

It asks for the first clear second because, asked for the clearest, it named the clip's last frame.
It sees the 5-frames-a-second pictures: at 10 it gave the same answers for twice the cost.
