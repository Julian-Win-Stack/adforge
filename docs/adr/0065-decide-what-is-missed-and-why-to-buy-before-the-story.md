# Decide what is missed and why to buy before the story

Approved by Julian on Dec 25, 2026, and shipped on his word of Dec 26, after seven ads were made
with it. It amends [ADR 0064](0064-a-storys-length-comes-from-its-parts.md): the short or longer
shape and its length stay; what a story stands on, and what is asked of each shot, change.
[Spec #2125](https://github.com/Julian-Win-Stack/adforge/issues/2125) ·
[Ticket #2130](https://github.com/Julian-Win-Stack/adforge/issues/2130)

## What we saw

Julian called the ads of ADR 0064 "definitely better", and "it hasn't meet the bar yet". Going
through the private boxes of the Ideas card, he found several asked too late to change anything.

- **"Why it matters" and "proof" came after the story was decided.** The change, with its first and
  last shot, was already written. The two answers could add a shot; they could not make the Producer
  build on them or drop a weak idea. Julian: "it has to take the action before it writes the
  stories ... After it has decided, nothing's gonna change".
- **They were often skipped.** 9 of 17 story ideas wrote "none" for "why it matters", 4 of the 7
  filmed ones among them. Of the 3 proofs that were filmed, 2 were only words laid over a finished
  story.
- **Nothing tied the ending to the price.** A dearer product was not asked for a bigger ending.
- **The part label said nothing.** All 8 longer stories carried the same five labels in the same
  order, and all 9 short ones the same three. Once the shape is known the label follows from the
  shot's number, and no code read it.
- **"What is different when this shot ends" explained a shot already written.** All 27 filmed shots
  got a line, some of them thin ("The stream stops"), and no shot was ever cut for it.
- **The swap check repeated proof, later and weaker.** An idea answered "An ordinary bowl could
  hold water" and went on unchanged.
- **A story could start with the product already on the person.** 1 of the 7 filmed ideas did, and
  Julian marked it "definitely a weak story and an ad".

## What we decided

- **Two things come before the story.** After the want, the Producer writes what this person loses
  or misses today without the product, then the scene that shows why to buy this product at this
  price. Only then the belief, the change, the sentence, the shape and the story. The order of the
  boxes on the form is the decision. Every story answers both. When nothing real is missed, the idea
  is not there yet.
- **The story starts without the product and ends in the moment the person wanted it for.** The
  first shot shows what they miss; the product is not on them, in use or in the picture. Getting
  ready belongs to the start or the middle.
- **Why to buy is seen.** Words on screen may name it and do not count alone, and a reason is never
  made up. The price is written beside it, and the pick is the idea whose ending is most worth it.
- **One question per shot, asked before the shot's own line:** what does it do for the story, and
  what would the viewer not understand, or not want, if it were cut? "Nothing" means there is no
  shot. It asks what the shot is for because, in Julian's words, "mostly, nothing's going to change
  because of a shot. but this shot can support the meaning of the entire story/ad". It comes first
  because a question asked after the shot only gets an explanation of it.
- **The part label and the swap check are gone.**

All of it is advice. The boxes may be left empty and code checks none of them.

On the same seven shops, from only the product link, no first shot had the product in it (1 of 7
before), all 7 last shots were in the moment the person wanted it for, and the reason to buy was
seen in 6 of 7 (Claude's reading).

## What we turned down

- Asking for the reason to buy before the want. That brings back ads built backwards from one
  feature, which [ADR 0062](0062-build-every-story-on-the-buyers-want.md) fixed.
- A check, a refusal or a retry for a weak answer: no refusal in code unless it is necessary
  (Julian, Dec 5).
- A second model that reads the answers. It comes back only if a test shows the Producer was told
  and still writes weak ones.

## What would change our mind

Stories about a look, a mood or a gift that turn into problem stories, or longer stories that fold
two parts into one shot now that the label is gone. The Ideas card also takes longer to write: 98
seconds in the middle case, 78 before.

## What it changes in the app

- The private boxes of the Ideas card and its shots, the pick, the note before the ideas, three tips
  pages (story, ad types, planning) and what a picked idea hands to the plan step.
- Nothing the shop owner sees. Chats that were sent the older note keep it word for word
  (`jobs/picture_rules.py`). An idea saved with the boxes that left the form (`part`,
  `different_at_end`, `swap`) still loads and hands over the message it did before
  (`plan_card.py:_in_the_older_form`).
