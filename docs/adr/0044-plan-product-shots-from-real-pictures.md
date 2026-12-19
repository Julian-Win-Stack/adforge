# Plan product shots from real pictures first

Julian approved this in [spec #1806](https://github.com/Julian-Win-Stack/adforge/issues/1806).
It extends [ADR 0041](0041-give-model-facts-before-the-producer-writes.md).

In December's saved ads, 27 of the 41 fixes Julian typed concerned the product
looking wrong. The picture model copies the product's use, size and details
from a picture that shows them. It guesses when its pictures leave those
features out.

Plan the product shot from the shop's real pictures, with the most exact ways
explained first. Keeping the real picture holds the shop's own pixels. Drawing
around it can widen the scene, with a product colour change when the ad calls
for one. Pasting the product or drawing from a real picture can keep the
photographed product or the way it is used. A new view with no matching picture
leaves the model to guess. The Producer can then choose another real view that
tells the beat, tell it without the product, or draw the requested shot and tell
the owner which photo would let it remake that shot. The ad can go ahead while
the owner considers sending a photo.

Give this order as advice with its reason. The Producer chooses how to make the
shot. The on-screen check reports how a picture looks and can guide the choice.
A picture that failed it can still start the clip.

Give the Producer the relevant facts in the last text it reads before it acts,
at five moments:

- Before the ideas, in the first full page answer, explain how to build shots
  from the real pictures the Producer has.
- Before the plan, at the owner's go or in the `take_owners_idea` answer, show
  the real-picture list and give the five ways, their trade-offs and the last
  resort.
- Before making pictures, in the new plan or scene answer, remind the Producer
  of the real picture each planned shot can start from.
- Before the film request, in the starting-picture answer, explain what action
  the real view can carry.
- At a repair, give the picture-fix facts and the real pictures showing ways
  to rework the shot.

The first plans in the prototype kept their ideas' pictures in all three trials.
The next shop ads can show whether the Producer keeps choosing real pictures
and the owner sees their exact product. Saved answers replay the text they
already had, as decided in [ADR 0026](0026-keep-the-producer-conversation-append-only.md).

## Give the paste its own place in the order

[Ticket #1878](https://github.com/Julian-Win-Stack/adforge/issues/1878) splits the
old fourth way into two. Pasting comes fourth because code puts the photo's own
product pixels over the model's copy. It suits a whole, unobstructed product from
the same side as the photo. Drawing the product from a matching photo comes fifth,
and drawing a view no photo shows comes sixth. The repair guidance also offers the
paste before a new drawing. The choice stays with the Producer.
