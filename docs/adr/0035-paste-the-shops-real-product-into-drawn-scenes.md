# The shop's real product is pasted into drawn scenes, never only drawn

Decided by Julian on Dec 11, 2026 (the go to build it) and Dec 12 (to ship the prototype he
judged, branch `prototype/real-product-in-scene`, to `main`). [Spec #1640](https://github.com/Julian-Win-Stack/adforge/issues/1640),
built in tickets #1641 to #1657.

## What we saw

Before this, the shop's real product could be in an ad only as a shop photo cropped to the frame,
or as a photo of the product alone put in a drawn place with no people. Every shot with a person
(a pendant on a neck, a bracelet on a wrist, a bottle in a hand) was drawn by the picture model,
product included. The drawing is never exactly the product: an engraving changes, a clasp is
invented, a colour drifts, and the size is a guess (a 9 mm cross drawn 1.2 to 1.7 times its size,
a 64 mm pendant 0.67 to 0.82 times, over 15 tries). A shop owner refused every ad made that way.

## What we decided

The Producer can ask for the shop's real product in any shot, people included: `use_shop_photo`
with `real_product_in_scene`, naming a shop photo and writing the whole scene
(`agents/scene_agent/new_place_photo.py`). Code cuts the product's solid body out of the photo
with a cut-out model (`jobs/product_cut_out.py:body_of`), lays it on a grey canvas at its true
size for the framing the Producer states (`frame_shows_cm`), the picture model draws the scene
and the people around it, and code pastes the photo's own pixels back over the model's copy
(`jobs/new_place.py:make`). The model draws the chain, cord or strap, so it fits the person.

The flow is one function with four seams, each its own module, each built and tested alone:

- **Not lined up** (`jobs/paste_not_lined_up.py`): when no tight fit holds, the best same-shape
  fit, then the outline, then the outline inside the copy finder's box; the copy's leftover
  beside the real product is covered.
- **Stand-in** (`jobs/paste_over_copy.py`): when nothing lines up, or the size can't be
  corrected, the model's copy is covered with the surface around it and the real product is
  pasted over it, at the copy's place, angle and join.
- **Size** (`jobs/paste_size.py`, `jobs/true_size.py`, `jobs/body_measure.py`): the person in the
  picture, measured by a vision check, sets the true size; the picture is resized smoothly round
  the product, or the stand-in pastes it at that size when a resize would bend something close by.
- **Light** (`jobs/paste_relight.py`) makes one relight call. It keeps the relight only when the
  product's outline, the scene's colour drift and the product's tint pass their tests. Excessive
  scene drift can make the colour correction tint a product whose original colour the model kept.
  When the app keeps a relight, it tells the Producer that it laid the photo's outline back on
  the relit product to check that its shape, size and place did not move.

Every later picture made from a pasted one keeps the real product: an edit and an end picture get
it pasted again over the model's new copy (`new_place.find_and_paste`,
`agents/scene_agent/real_product_again.py`), and a closer cut pastes it again at its known place
(`close_frame._pasted_again`). The Producer is advised to pin the last frame when the shot
allows it ([ADR 0046](0046-advise-a-fixed-last-frame-for-the-real-product.md)).

**A picture is never lost.** Every branch ends in a saved picture, at worst the drawing as the
model drew it, and the Producer is told which product the picture holds before anything else:
the photo's own pixels (with how they got there, the size and the light), or the model's copy and
why. A seam that raises keeps what the flow had before it and records `new_place_step_failed`.

## Turned down

- **Drawing the product better** (a sharper picture model, the look line, the product redraw):
  each helps, but a drawing is still a drawing; the owner judged the product "not theirs".
- **Real pixels only where no person is**: the shots owners want most have people in them.
- **Cutting the model's copy down to the true size**: it left what Julian called a sticker; the
  smooth resize keeps the chain, shadow and light with the product.
- **Retrying the relight or a paste until it passes**, and **code deciding paste or draw**: not
  built (Julian, Dec 12). The Producer decides, from what it is told.

## What would change our mind

A picture model that keeps a laid product's pixels exactly, so no paste is needed; or judged ads
where the pasted product looks stuck on more often than a drawn one looks wrong.

## Known limits

In [limitations](../limitations.md): the pasted product keeps its photo's angle; a stand-in's
cover shows on a busy surface; the relight is kept on about 7 of 10 pictures; pinned clips held
the real product in 8 of 10.
