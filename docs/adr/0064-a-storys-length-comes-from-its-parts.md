# A story's length comes from its parts, and every shot changes something

Approved by Julian on Dec 25, 2026: "i want to ship this version" at 6:00 PM PT, after he watched
seven ads made with it. It amends [ADR 0062](0062-build-every-story-on-the-buyers-want.md): the
story still starts from the buyer's want; this decides its shots and its length.
[ADR 0065](0065-decide-what-is-missed-and-why-to-buy-before-the-story.md) amends it: "why it matters"
and "proof" are asked before the story, and each shot says what it is for instead of what changes.
[Spec #2121](https://github.com/Julian-Win-Stack/adforge/issues/2121) ·
[Ticket #2122](https://github.com/Julian-Win-Stack/adforge/issues/2122) ·
[Ticket #2123](https://github.com/Julian-Win-Stack/adforge/issues/2123)

## What we saw

Julian watched seven ads made with ADR 0062: 2 passed, 1 was "somewhere meets the bar", 4 were not
good. "I didn't get to feel anything. The ad is so short."

- **All seven ran 14 to 16 seconds**, whatever they had to tell. The ones he liked best were a before
  and an after that two pictures can tell. Both "problem then solution" ads failed: they never
  showed why the problem matters, or why this product at this price.
- **Two texts asked for that.** "When it feels crowded, cut a beat before adding seconds", and four
  cases for about 20 seconds (a jump in time, the product used as a step of its own, a second
  person's reaction, a turn that needs building up to). There was no box to write a case in. Every
  box the Producer had to fill was filled, 7 of 7; the advice with no box was followed in 0 of 7.
- **Some shots changed nothing**: "she lifts the lamp", "she sets it by her bed".
- **Nothing showed what the change made possible.** The last shots were the product worn or in
  place with the person looking on, and 3 of the 7 ended on a look at the camera nobody asked for.

## What we decided

- **The parts give the length.** The Producer writes what a stranger would say of the before and the
  after alone. If they want the product from those two pictures, the story is the before, the change
  and the after: about 15 seconds. If they would ask "so what?" or "why this one, at this price?",
  it is built: the setup, why it matters, the change, the proof and the after: about 20 seconds, 22
  at most.
- **In a built story "why it matters" and "proof" are each a shot of their own**, and each has a box.
- **Every shot changes something.** A line per shot says what is different when it ends. A shot with
  nothing to write is cut, and its seconds go to the last shot. Carrying the product or putting it
  down is not using it. A story that moves has two places that look clearly different.
- **The feeling shows in what someone does.** At the change and in the last shot, a person or an
  animal does the next real thing the change makes possible, with the eyes on something inside the
  frame. No smile, no held look, nobody only watching.

All of it is advice. The boxes may be left empty and code checks none of them. A length the owner
chose still decides.

On the same seven shops, from only the product link, the ads ran 14 to 22 seconds, all 27 shots had
their line, and no last shot ended on a look at the camera (3 before; Claude's reading). Julian: "this
is definitely better. but i would say it hasn't meet the bar yet."

## What we turned down

- A face as the reaction (a small smile, a nod, a held look). Julian had graded that "AI behavior
  as well" (Dec 17), and the video model plays it bigger than written.
- Better advice with no box: that is what was not followed.
- A check or refusal for an empty box: no refusal in code unless it is necessary (Julian, Dec 5).
- Naming unboxing as a shot that changes nothing. Julian was not sure about it.

## What would change our mind

Built stories that viewers find slow, or practical products that keep being told as "two pictures"
(1 of the 7: work scrubs, 14 seconds, no problem shown). The Ideas card also takes longer to write:
78 seconds in the middle case, 67 before.

## What it changes in the app

- The private boxes of the Ideas card and its shots, the note before the ideas, four tips pages
  (story, ad types, planning, people) and what a picked idea hands to the plan step.
- The people notes before the plan and before filming, the `film` form's actions box, and the place
  boxes of the plan and draw forms.
- Nothing the shop owner sees. Chats that were sent the older notes keep them word for word
  (`jobs/picture_rules.py`), and cards saved without the new boxes still load.
