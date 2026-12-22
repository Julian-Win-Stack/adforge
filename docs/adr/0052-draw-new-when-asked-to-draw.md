# Draw a new picture when the Producer asks for one

Approved by Julian on Dec 22, 2026 ("Go, no check", then "Merge and deploy it"). It reverses
the part of [ADR 0047](0047-check-the-side-before-drawing-a-product-shot.md) about a kept-photo
attempt and its fallback, and the code-kept plan photo that
[ADR 0044](0044-plan-product-shots-from-real-pictures.md)'s plan lines described.

## What we saw

When a scene's plan named a shop photo good enough to keep, code drew the scene around that
photo whatever the Producer asked for. A `draw_product_shots` or `draw_scene_picture` call was
swapped for a draw-around, and its real size, what touches the product, its product words and
the look line were dropped.

Live, Dec 19 to 21: 83 draw-around pictures in 27 chats, looked at one by one.

- Forced by code: 63 in 21 chats (60 from `draw_product_shots`, 3 from `draw_scene_picture`).
  The picture model dropped the laid photo in 48 (32 not found in the result, 16 redrawn as a
  wider shot), and code kept that free drawing. Of the 15 where the photo stayed, 7 were good,
  4 were the wrong shot, 3 were flagged by the picture check and 1 was unclear.
- Asked for by the Producer (`use_shop_photo`, `draw_around`): 20 in 9 chats; the photo stayed
  in 19.
- Two ring ads showed two different rings: the Producer asked for a new drawing of a finger
  through the ring, code painted around a ring-on-white photo instead, the model dropped it, and
  the leftover free drawing was kept.

## What we decided

`draw_product_shots` and `draw_scene_picture` always draw a new picture, with the plan's photo
as the one starting photo or as a reference. A draw-around happens only when the Producer asks
for it with `use_shop_photo`, method `draw_around`. The tool texts and the line after the plan
say so and name how to ask. Julian: "we only add code guardrail when we have no option".

A planned photo that shows the shop's own person beside the ad's cast is still drawn from, with
that reason, so no draw is refused for it. A drawing from the plan's own keepable photo keeps the exemption the draw-around had from
the drawing limit after a second product flag and from the blank `drawn_because` refusal, so
the change adds no refusal. Shots and steps saved before the change still finish
the way they started.

## What we turned down

- Keeping the forced draw-around and only drawing new when it fails: the free drawing it leaves
  is made without size or touch, and 48 of 63 failed.
- A check of the shot's moment against the photo before forcing it: a new check, when the
  Producer already says which way it wants.

## What it costs

The 7 good forced pictures become new drawings unless the Producer itself picks the draw-around.

## What would change our mind

Live ads where the Producer draws new from a photo that could have been kept, and the new
drawing gets the product wrong where a draw-around would have kept it.
