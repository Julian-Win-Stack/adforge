# Take paste by default off main

Decided on Dec 14, 2026. This decision supersedes ADR 0036.
[ADR 0036](0036-paste-the-real-product-by-default.md) · [Spec #1688](https://github.com/Julian-Win-Stack/adforge/issues/1688)

## What we saw

Julian judged the 12-shop picture round on main with paste by default "not shippable". A paste
with a hand or a thing on the product was right in 4 of 11 pictures, and a paste alone in 9 of 13.
The paste that was live before (ADR 0035) made about 25 pictures for the market shops, and he
marked none of them wrong. Drawing a product shot bare first (ADR 0037) fixed the market's wrong
drawings: a brush head measured 1.44 against the real 1.46, where live drew 1.20 to 1.28.

## What we decided

Main pastes the shop's real product the way it did before spec #1688: whole, with nothing in front
of it, people allowed (ADR 0035), and an unpinned clip of such a picture is refused again (ADR
0034). Main keeps the two-request drawing of ADR 0037, the facts the Producer is told about it, and
the look line written once. Everything spec #1688 added for pasting comes off: planning every shot
around a shop photo view, the Ideas-card photo list, pasting again after an edit, the relight's
broad brightness, Recraft sharpening, laying the paste anywhere, splitting photos into pieces,
keeping what lies on a paste and the hand fix, the film facts in place of the pin refusal, and the
picture check's flat-on-the-body sentences.

## Where the code is

Branch `keep/main-dec14-paste-by-default` holds main as it was, paste by default included.

## What would change our mind

A paste with something on the product that Julian judges right as often as a plain paste.
