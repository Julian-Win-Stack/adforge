# Check the side before drawing a product shot

Approved by Julian on Dec 18, 2026. [Spec #1875](https://github.com/Julian-Win-Stack/adforge/issues/1875) · [Draw ticket #1894](https://github.com/Julian-Win-Stack/adforge/issues/1894)

The picture model copies a product's parts from the one shop photo it sees. When the
camera needs a side that the photo does not show at all, the model makes up that side.
A first check also refused a partial turn from a straight-on photo. Julian said it was
too strict, and a three-quarter view drawn from a straight-on photo kept the tested
tee's details 5 of 5 times.

Before admitting a draw, ask a vision model whether the shot needs a completely
unseen side. A partial turn is allowed. Changes in pose, distance, place and person
are allowed. This is an exception Julian approved to the rule that a required box
accepts what is written. The check protects the product's appearance, using the
shot's description and actual source photo, and refuses only a known unseen side.

A refusal leaves the draw group unstarted and offers a turn of the camera, a change
of action or a different photo, with the library's side labels. The check runs
before the ad's draw lock, keeps its answer for the exact photo and words, and lets
the draw go ahead when it cannot answer. A kept picture, a resumed draw call, and
an archived replay skip the check. If a fresh kept-photo attempt falls back to drawing a
new picture, check the fallback before sending its own picture request. Set
`SIDE_CHECK_BEFORE_DRAW=0` to turn the check off.

The narrower question answered correctly 44 of 45 times by hand. It stopped a back
view, the other ear of a headset and the other face of a two-faced product 3 of 3
times each. In prototype calls, the three-quarter plan passed 5 of 5 and back and
other-ear views were refused 7 of 7.
