Superseded by ADR 0036 (Dec 14 2026): the refusal is removed and the facts are told.
[ADR 0036](0036-paste-the-real-product-by-default.md)

# An unpinned clip of a picture holding the shop's real product is refused

Decided by Julian on Dec 11, 2026, as part of the go to build the real product in scenes.
[Spec #1640](https://github.com/Julian-Win-Stack/adforge/issues/1640) (part 9),
[ticket #1646](https://github.com/Julian-Win-Stack/adforge/issues/1646). Widens
[ADR 0033](0033-refuse-an-unpinned-clip-of-a-small-tiny-product.md) to one more kind of
picture; 0033 still holds for drawn pictures.

The video model redraws a product's small parts within about a second of a clip whose last
frame is not fixed. For a drawn product that is one drawing turning into another. For the
shop's real product it turns the real thing into a look-alike. Measured on the real-product
prototype: unpinned clips from a starting picture holding the shop's real product kept it in
0 of 2; clips pinned to a close last frame made from the real product kept it in 6 of 6, and in
a later round 8 of 10.

Now a starting picture whose ruling has `real_product: true` gets, with its answer and in place
of the tiny-product line, the fact (`agents/scene_agent/small_in_frame.py:REAL_PRODUCT_FILM_FACT`).
`film` from it with no **pinned last frame** is refused before anything is sent, paid or
counted as a try, with "Not filmed, nothing was charged." and the fact
(`agents/one_agent_filming.py:FilmScene._refuse_an_unpinned_clip`). The size of the product
doesn't matter, and neither does whether it is tiny. The ways around are ADR 0033's: a pinned
last frame (an end picture, or a push in to a close frame), `TINY_FILM_BLOCK=0` (turns both
refusals off; the fact stays), and an archived-clip replay. Every refusal is recorded as the
developer notice `tiny_film_blocked`, its text saying the picture holds the shop's real product.

`real_product` is set by code only, never by a model, and is left out of the ruling the
Producer reads (`picture_check.told`). A shop photo fitted to the frame by `use_shop_photo`
(crop or extend) gets it when the drawn-product finder finds the product, with the shop photo as
its reference (`small_in_frame.measured_real_product`). The same call keeps the main part's
height and the picture's on the ruling. Not found, or a failed find, marks nothing and fails
nothing; a failed find is recorded as the developer notice `real_product_not_measured`. A
picture with the shop photo's own pixels pasted in gets it too, and so does an edit of one once
code pastes the real product again
([ADR 0035](0035-paste-the-shops-real-product-into-drawn-scenes.md)).

This refusal is in the truth group of AGENTS.md ("What the Producer is told or refused"): the
ad would show a look-alike where the plan says the shop's real product. The Producer is told
the fact first, with the picture; the refusal is the last net, costs nothing, and names both
ways out.

## Turned down

- **Only for tiny products**, as ADR 0033: the real product turned into a look-alike in 2 of 2
  unpinned clips whatever its size.
- **Telling only**: no real-product run tested telling alone. The tiny rule's runs showed the
  Producer films unpinned after being told twice, and here an unpinned clip costs the very
  thing the shot is for.

## What would change our mind

Unpinned clips of a picture holding the shop's real product that keep it, or refusals that stop
shots the owner wanted and that would have held.
