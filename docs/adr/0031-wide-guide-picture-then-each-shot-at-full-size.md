Superseded by [ADR 0037](0037-draw-a-product-shot-bare-first-with-no-wide-guide.md): no wide picture is drawn any more.

# The wide picture is a guide; each product shot is drawn alone at full size

Decided by Julian on Dec 10, 2026. [Spec #1554](https://github.com/Julian-Win-Stack/adforge/issues/1554), [ticket #1559](https://github.com/Julian-Win-Stack/adforge/issues/1559)

Every product shot was drawn on its own with `draw_scene_picture`, so the people, the room and
the product differed from shot to shot. Drawing an ad's product shots together in one wide
picture keeps the people, clothes, room and light the same. But a panel cut out of a four-shot
wide picture has 936x1712 real pixels: enlarged to the frame it was soft (sharpness median 174
against 424 for shots drawn alone), and the video model makes softness worse. And shots drawn
in one picture still differed in the product (two of four panels had a loop the real product
lacks), so drawing together does not make the product the same.

Now `draw_product_shots` (`backend/agents/product_shots.py`) draws the shots first in one wide
picture, only as a guide. Code then draws each shot alone at full size, from the shop's real
photo first, that shot's panel second and the look line ([ADR 0030](0030-one-look-line-per-product.md)):
the real photo and the look line carry the product, the panel carries the people, room, light,
framing and pose. The wide picture is never filmed, checked, cut into a starting picture or
put in the library. A bad shot is redone alone from its same panel; the wide picture and the
other shots stay.

Each shot is its own call made by code (agent `producer_shot`), with its scene's ordinary
starting-picture step, so it is checked, counted, kept and given to the Producer exactly as a
drawn picture is. The call stays out of the Producer's conversation, which holds only the one
`draw_product_shots` call it made; the Pause and the "still being made" line count its steps
as the Producer's.

## Turned down

- **Film each panel as it is** (the playbook's old line "Film each shot from its panel"): soft.
- **Record the panel among the picture's sent photos** (the prototype): a sent picture with no
  library number reads as a drawn place, so every such starting picture was called out of date
  and could not be filmed. The panel is kept in the picture's form.
- **Draw a new wide picture for a redo:** it would change the shots the owner already liked.

## What would change our mind

Graded ads where shots drawn at full size drift from their panel (person, room or framing)
more than shots drawn on their own differ from each other.

## Consequences

- Product shots are drawn twice: one wide picture per group of up to four, then each shot.
- A full-size shot can still differ from its panel in the person, room or framing.
- A panel that shows the product wrong is still sent; its line says the product's look is not
  taken from it.
