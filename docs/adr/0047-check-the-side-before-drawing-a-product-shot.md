# Check the side before drawing a product shot

Approved by Julian on Dec 18, 2026. Amended by [ADR 0052](0052-draw-new-when-asked-to-draw.md): code no longer keeps a plan photo on its own. [Spec #1875](https://github.com/Julian-Win-Stack/adforge/issues/1875) · [Draw ticket #1894](https://github.com/Julian-Win-Stack/adforge/issues/1894)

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
new picture, check the fallback before sending its own picture request (since
[ADR 0052](0052-draw-new-when-asked-to-draw.md), only shots saved before Dec 22 2026 make such an
attempt). Set
`SIDE_CHECK_BEFORE_DRAW=0` to turn the check off.

The narrower question answered correctly 44 of 45 times by hand. It stopped a back
view, the other ear of a headset and the other face of a two-faced product 3 of 3
times each. In prototype calls, the three-quarter plan passed 5 of 5 and back and
other-ear views were refused 7 of 7.


## Also check what is hidden when the product is opened

Julian approved the second question on Dec 19, 2026 ([ticket #1935](https://github.com/Julian-Win-Stack/adforge/issues/1935)).
In the same request, ask separately whether the shot needs an inside or a taken-apart
state the photo never shows. The two questions share a request and keep their own
answers. Combining them into one question made the side check stricter. A preexisting
receipt without the second answer still counts and is read as false.

The check runs when a plan is saved, when a scene is edited or added, before a draw
and before a fresh draw-around fallback. A shot can get the unseen-side line, the
opened-up-state line or both. Each line names the scene, what is absent and the
library photo. The ways on include turning the camera, changing the action, choosing
a photo or showing the moment without the product.

The optional `owner_asked_for` box takes the owner's own words in the plan, scene edit
or addition, draw and redo. Code checks that the quote is one or more full sentences
the owner typed in messages the Producer had read. Verified words skip both questions and the Producer is told
to tell the owner that part of the product may be guessed. A quote absent from those
messages is reported and the questions still run. A blank edit keeps the saved
quote and a blank draw uses it. The existing switch disables both questions.

On Dec 19, six opened-up shots were refused in all three runs each. Four were caught
by the new question and two by the side question. Four shots that should pass did
so three of three times each. The side question stayed correct in 43 of 45 answers.
One tested three-quarter view still occasionally gets refused.
