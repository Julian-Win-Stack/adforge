# An unpinned clip of a tiny product small in the frame is refused

Decided by Julian on Dec 11, 2026. [Spec #1623](https://github.com/Julian-Win-Stack/adforge/issues/1623), [ticket #1630](https://github.com/Julian-Win-Stack/adforge/issues/1630)

Widened by [ADR 0034](0034-refuse-an-unpinned-clip-of-the-shops-real-product.md) to a picture holding the shop's real product, whatever its size.

The video model redraws the product in every frame, and a small product thins within seconds.
On one 9 mm cross in filmed ads, 36 to 73 px tall in a 1920 px frame turned thin and flat by
about 3 s; 82 px and up held; with the clip's last frame pinned to a close picture it held.

A prototype told the Producer this fact twice: at planning, and with each starting picture
where the product was measured small. In the next test ad the Producer still filmed 2 of 4
such shots unpinned (45 and 57 px of a 2048 px picture), and the cross was thin and flat by 3 s
in both.

Now `film` refuses that call, before anything is sent, paid or counted as a try, when all of
these hold (`backend/agents/one_agent_filming.py:FilmScene._refuse_an_unpinned_clip`):

- the product is tiny (main part under 30 mm, `jobs/tiny_product.py:is_tiny`);
- the starting picture's kept ruling measures the main part under 4.5% of the picture's height
  (`agents/scene_agent/small_in_frame.py`); no measurement is not small;
- the clip has no pinned last frame: no end picture, and not a push in to a close frame. A pull
  back ends on the wide picture, so it is not pinned here;
- `TINY_FILM_BLOCK` is on (the default).

The answer names the measured size, the video fact and the two ways out: a starting picture
with the main part at least 4.5% of its height (given in pixels for that picture), or a pinned
last frame with the action kept small. Every refusal is recorded as the developer notice
`tiny_film_blocked`: a record of the rule working, not sent to Sentry and not shown to the
owner. Clips filmed from example pictures or a video moment are not touched.

This is the one refusal of spec #1623. It is in the truth group of AGENTS.md ("What the
Producer is told or refused"): a product whose shape differs from the shop's is the wrong
product. It follows a real run where the Producer got it wrong after being told, refuses a paid
step only, and is decided by measured numbers only.

With the refusal, in the prototype: one test ad had 2 refused calls on one shot (39 px, then
66 px after a closer redraw), then an end picture; two more ads had 1 refused call in 9; the
cross kept its shape to the last frame in all 9 shots that show it.

## Julian's conditions

- It reaches only tiny products.
- Every refusal is recorded.
- One setting turns it off (`TINY_FILM_BLOCK=0`); the size fact in the picture's answer stays.

## Turned down

- **Telling only**: told twice, the Producer still filmed 2 of 4 small shots unpinned.
- **"About twice as big" as the way out**: the Producer redrew a shot from 39 px to 66 px,
  still under the line, and was refused again. The answer now gives the passing height.
- **Widening it** to drawn products of 30 mm or more, by kind of product, or by the Producer's or
  a model's opinion of who cares about accuracy. (A picture holding the shop's real product is
  refused whatever its size: ADR 0034.)

## What would change our mind

Clips of a small tiny product filmed unpinned that keep their shape, or refusals that stop
shots the owner wanted and that would have held.
