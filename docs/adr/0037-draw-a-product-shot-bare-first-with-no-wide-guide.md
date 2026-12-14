# A drawn product shot is drawn bare first, with no wide guide picture

Decided by Julian on Dec 14, 2026. [Spec #1688](https://github.com/Julian-Win-Stack/adforge/issues/1688) part 16, [ticket #1707](https://github.com/Julian-Win-Stack/adforge/issues/1707). Replaces [ADR 0031](0031-wide-guide-picture-then-each-shot-at-full-size.md).

`draw_product_shots` drew an ad's product shots first in one wide picture, then each shot alone at
full size from the real photos first and its panel second (ADR 0031). The drawn product often
came out wrong: a carder's long head drawn nearly square, a box lid too short. Two causes, found
on the real requests of the Dec 13 2026 market ads (the tool ran in all 13 chats, 23 calls):

1. **The panel.** In a panel the product is small and often wrong, and the full-size picture
   copied the panel's product in spite of the line that said not to. ADR 0031 already listed
   "a panel that shows the product wrong is still sent" as a consequence.
2. **Something on the product as it is first drawn.** When the shot's words put a hand on the
   product, wool on a brush's pins or food on a board, the picture model guessed the covered
   parts and changed the product's outline and proportions.

Neither alone explains it; both must go. Measured with the app's picture model on the real saved
requests, 2 pictures per case, 5 products ("right" = outline, proportions, parts and print match
the shop photos):

| The request | Right |
| --- | --- |
| As it was sent | 0 of 10 |
| Only the panel removed | 3 of 10 |
| Product bare, panel kept | 1 of 8 |
| Product bare **and** no panel | 10 of 10 |
| Then a second edit call adds the hand, wool or food | 10 of 10 stay right |

The carder's head, long side over short side, real 1.46: as sent 1.20 to 1.28; bare without the
panel 1.43 and 1.46; after the add call 1.47 and 1.46.

Now `draw_product_shots` (`backend/agents/product_shots.py`) draws no wide picture and sends no
panel. Each shot has a required box, `on_product`: what touches, holds or lies on the product,
or "nothing". Code draws each shot with the product bare and whole (`draw_product_shot`), then,
when the box names something, adds it in a picture edit that keeps the product as drawn
(`draw_product_shot_add`). The check, the product redraw and the true-size step run on the final
picture. A redo draws both calls again with the change. All shots of one call are one group.
People, clothes, room and light are kept matched through `people_place_light` and the cast
pictures. What the words leave open (the table, loose props, cloth, the light) drifted between
shots without the wide picture: in the prototype's bench the loose wool in the background changed
colour in every later shot. So every later shot's first call also sends, last, the first shot's
final picture (call 2's when it ran, else call 1's), with a line to match its table, background
props, cloth, loose things and light only, the product still coming from the shop's real photos.
All shots start together, so a later shot looks for that picture every 3 s for at most 420 s, and
draws without it when the first shot's step ended without a picture, the time is up, or the
picture model's reference limit is already reached; a failed attempt alone does not end the wait,
because the gateway tries a picture again. Nothing is
refused or told for it. Measured: background props matched the first shot in 6 of 6 pictures
(without it they changed every time) and the carder head stayed right (1.42 to 1.52, real 1.46).

## Turned down

- **Keep the wide picture and send the panel only to the add call:** measured, it changed almost
  nothing.
- **A switch back to the old path:** one path only.
- **The same two calls in `draw_scene_picture`:** its drawings were already right in the test
  (28 pictures), so it is not built.

## What would change our mind

Graded ads where shots drawn this way drift from each other in people, room or light more than
the product gains.

## Consequences

- One picture edit more per shot that has something on the product; one wide picture fewer per
  call.
- A call of several shots takes about one shot's drawing time longer: the later shots wait for
  the first shot's final picture.
- What no shop photo shows is still made up (a watch's band ends, a word on its dial).
- With the product bare and whole, the picture model may draw print on a side that has none; the
  picture check fails it and a redo fixes it.
- The Producer still sometimes writes a hand on the product into the description, so call 1 is
  not always bare.
- The board showed no clear gain; the test was small (2 to 3 pictures per case).
- The add call can still cover print; its keep line asks it not to.
- **Dec 14 2026 (spec #1688 part 18):** `draw_scene_picture` stays for any picture, with or
  without the product. The Producer is told the bare-first fact where it draws (the tool's
  description, a starting picture whose check failed on the product, and the owner's product fix,
  which gained "I draw it myself"), and writes why a picture is drawn in one step in a box,
  `one_step_because`, whose words are never judged; only a blank is refused. Julian, Dec 14 2026
  12:52 PM PT: told, not forced, so the Producer can cover edge cases itself.
