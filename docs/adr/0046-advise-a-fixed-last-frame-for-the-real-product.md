# Advise a fixed last frame for the real product

This supersedes [ADR 0034](0034-refuse-an-unpinned-clip-of-the-shops-real-product.md).
Julian approved the change on Dec 18, 2026 in [spec #1875](https://github.com/Julian-Win-Stack/adforge/issues/1875)
(Fix 7, [ticket #1880](https://github.com/Julian-Win-Stack/adforge/issues/1880)).

The video model redraws small product parts within about a second. In the real-product
prototype, the product held in 0 of 2 clips without a fixed last frame, 6 of 6 with one,
then 8 of 10 with one in a later round. The blanket refusal made many shots fall back
to a drawn starting picture. A worn product turning with the body, a fast or large
action, or a talking shot may need to end without a fixed picture.

The starting picture advises the Producer to use a fixed last frame made from the real
product when the action allows it. When the action needs an open ending, film for 2 to
4 seconds, keep the same side to camera, keep the product unobstructed and keep it
large in the frame. `FilmScene._refuse_an_unpinned_clip` continues to enforce
[ADR 0033](0033-refuse-an-unpinned-clip-of-a-small-tiny-product.md), including when
the starting picture holds the real product. The starting picture gives both facts
when both apply.

## What would change our mind

A product that visibly changes in the new unpinned clips Julian grades is evidence to
restore the real-product refusal.
