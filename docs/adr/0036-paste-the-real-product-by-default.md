# Paste the real product by default

Superseded by ADR 0038 (Dec 14 2026): taken off main before it was deployed. Main pastes as it did
before this page (ADR 0034 and 0035 apply). The code is kept on branch `keep/main-dec14-paste-by-default`.
[ADR 0038](0038-take-paste-by-default-off-main.md)

Decided on Dec 13, 2026, and refined on Dec 14. This decision supersedes ADR 0034.
[ADR 0034](0034-refuse-an-unpinned-clip-of-the-shops-real-product.md) · [Spec #1688](https://github.com/Julian-Win-Stack/adforge/issues/1688)

## What we saw

Every wrong product in the 15 market ads was a drawing. The Producer planned the story before
seeing what views the photos could give it. In the prototype's 12-product round, the real product
went from 31 of 45 shots to 40 of 47. Of those 40, 38 looked right and two looked wrong. Both
were pictures of the same ring worn on a finger.

## What we decided

Plan each product shot around a view a shop photo shows. A shot can fit the shop photo to the
frame or paste its pixels into a drawn scene. A view the photos cannot give is drawn. Held, used
and partly covered products can be pasted too. Code keeps what lies in front of the paste and can
redraw a drawn hand to grip the real product, then lay the real pixels back.

The Ideas-card answer gives the Producer each photo's view before it writes the shots. The shop's
gallery supplies the originals. A photo can be split into its separate things and the Producer
can choose its product pieces. A paste can be placed across or down the frame, turned, or laid
wider than the frame. The relight lends the pasted product its broad brightness while its colour
and print come from the photo. [ADR 0035](0035-paste-the-shops-real-product-into-drawn-scenes.md)

## What we gave up

- The look line's test-and-rewrite rounds.
- The unpinned-clip refusal for a picture holding the real product.
- Paste refusals for a photo that cuts off the product or fails the on-screen check.
- Sending the plan back for a blank which-photo box.
- Refusing a drawing until a reason is written.

The tiny-product checks and the owner's product look check still apply. The existing picture
check's physics question now names a flat paste over a body as an example.

## Turned down

- Forcing a paste. The Producer learns what views and pictures can give it and chooses the shot.
- Pasting the product into every video frame.
- Adding another review step for pasted pictures. The existing physics question gives the
  feedback described above.

## Known limits

A photo gives the product from its own side and in its own state. A different angle can defeat
the line-up, and small products worn at an angle can look flat. Colour stays the photo's under
coloured light. A covered part missing from a photo stays missing unless the shot covers that
spot again. A hand fix can be dropped when the redraw moves the product. On film, turning can
reveal a side the photo never showed, even with a pinned ending. [Picture limits](../limitations.md) · [Film limits](../h3-limits.md)

## What would change our mind

Graded ads where the real product looks wrong more often after a paste than in a drawing, or a
picture or video model that reliably keeps the shop's product details from its photos.
