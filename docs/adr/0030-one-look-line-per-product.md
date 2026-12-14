# One look line per product, written by code, added to every product drawing

Decided by Julian on Dec 9 and Dec 10, 2026. [Spec #1554](https://github.com/Julian-Win-Stack/adforge/issues/1554), [ticket #1555](https://github.com/Julian-Win-Stack/adforge/issues/1555)

The product the app drew was not the shop's real product, and it changed from shot to shot.
The Producer wrote the product's look again in every drawing request, in different words each
time: four requests in one real chat invented "a small bail" a 9 mm cross did not have, and
the four product shots of one ad ended with four different crosses.

Now the app writes the product's look once, right after the page is read: the **look line**
(`backend/jobs/product_look.py`). A separate vision call (the writer, not the Producer)
answers fixed parts, the same for every physical product, from the shop's real photos only
and from proportions measured on one enlarged cut of the product. A page size is tied to a
part only when a measure shows which part it belongs to: in a prototype round the writer
copied "9 mm x 2 mm" onto the wrong part and every drawing came out slim. The parts are saved
with the product and code joins them, so a later fix can change one part. Code adds the look
line to every starting picture, edit and end picture that draws the product, after the
Producer's own words. The Producer reads it on the Product card and is told, as a model fact,
that a look written again in other words gives the picture model two descriptions to choose
from. Nothing is refused.

Three prototype rounds on one product led here; the third (fixed parts, measured, tested)
was judged much better by Julian.

## Turned down

- **The Producer writes the look.** It already did, differently in every request.
- **One free paragraph.** The first prototype's paragraph measured nothing and copied a page
  size onto the wrong part.
- **Blocking a drawing until the look line passes.** A failure never blocks: drawings go
  without it and a developer notice says why.

## What would change our mind

Graded ads where the look line itself makes the product wrong more often than it fixes it,
for example because the picture model follows a measure in words worse than the photo.

## Consequences

- Every drawing repeats the look line until it is corrected, so a wrong reading is repeated
  too; the owner sees it and can correct it (#1558).
- One extra background step per product (about $0.10 for the writer and measuring pick).
- The first product drawing waits for the look line if it is still being written.

Dec 14 2026: the test-and-rewrite rounds (#1557) were removed; the look line is written once (spec #1688).
