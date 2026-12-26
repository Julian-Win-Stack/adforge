# Build every story on the buyer's want, with what is special as the proof

Approved by Julian on Dec 24, 2026 (the story changes at 10:58 PM and 11:05 PM PT, the shot changes
at 11:03 PM PT), and "ship it" on Dec 25 at 1:23 PM PT after he watched seven ads made with it.
It amends [ADR 0053](0053-write-the-story-first-and-pick-pictures-at-the-plan.md): the Producer
still writes the story first and picks pictures at the plan, but the story now starts from the
want. [Spec #2102](https://github.com/Julian-Win-Stack/adforge/issues/2102) ·
[Ticket #2103](https://github.com/Julian-Win-Stack/adforge/issues/2103). Amended by
[ADR 0064](0064-a-storys-length-comes-from-its-parts.md), which decides a story's shots and length.

## What we saw

Julian judged the first ads of 7 shops on live by "if I were the shop owner I would post this":
2 passed and 5 failed, with "Why would I buy this?" and "never really sold the product".

Each failed idea was one feature that sets the product apart (no minimum order, no cord, 11
pockets, solid copper) with a small problem built backwards from it. Three texts asked for that:

- The swap check: "rebuild it on what only this product has".
- The note before the ideas: "The stories on one card sell different reasons to buy."
- The pick: "the one a stranger follows most easily on one watch".

One shop had two ads from the same page on the same day. The one Julian marked yes ends with the
rider wearing the jersey on a mountain road. The one that failed never shows it worn.

In the 5 fails, 7 of 19 shots showed the product with nobody using it. Every shot Julian called
useless was one of these. The tips asked for them.

## What we decided

- The Producer first writes why anyone wants this kind of product, in a new private box on the
  Ideas card (`want`), and builds each story on such a want. The story ends with the buyer having
  what they wanted, the product worn or in use.
- What is special about the product is the proof inside the story, not the story.
- In a story, every shot from the product's first one on has someone using or wearing it. The
  close look is a close shot of it in use. The end card carries the clean product picture.
- Three ideas stand on different wants when the product has several big ones, and on the same want
  with another person or moment when it has one.
- The pick is the idea that would make a stranger want the product most. Easy to follow is asked
  of all three ideas instead of deciding between them.

What an idea says about the product still comes only from the page. The buyer's side need not.

All of it is advice. The want box may be left empty and code checks none of this.

On the same 7 shops, from only the product link, the want box was filled 7 times of 7, no shot out
of 19 showed the product with nobody using it, and 5 of the 7 picks were built on a want and ended
with the buyer having it (Claude's reading). Julian: "i think this is a lot better now". He also
said the ads do not meet his bar yet.

## What we turned down

- Adding the want on top of the old texts. The Producer would read one text asking for the want and
  another asking for the feature, so the three texts above were replaced.
- A check or refusal for an empty want box or a shot nobody uses the product in: no refusal in code
  unless it is necessary (Julian, Dec 5).
- The same rule for product-shot ideas. They have no story, and an owner who asks for them gets
  them as before.

## What would change our mind

Ads that fail because the story could sell any product of its kind, or because the viewer never
sees clearly what the product is.

## What it changes in the app

- The private boxes of the Ideas card, the guidance for the three ideas and the pick, the note
  before the ideas and five tips pages (story, ad types, planning, starting guide, people).
- The owner's "Sells:" line says what the buyer wants and gets. Nothing else on the card changes.
- Chats that were sent the older note keep it word for word (`jobs/picture_rules.py`), and cards
  saved without the want box still load.
