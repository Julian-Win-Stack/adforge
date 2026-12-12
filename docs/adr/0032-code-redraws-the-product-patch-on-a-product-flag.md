# Code redraws the product's patch on a product flag

Decided by Julian on Dec 11, 2026. [Spec #1623](https://github.com/Julian-Win-Stack/adforge/issues/1623), [ticket #1627](https://github.com/Julian-Win-Stack/adforge/issues/1627)

When the picture check failed the product in a drawn picture, the picture went to the Producer
as it was, and the Producer often filmed it anyway. A small product is the worst case: the
picture model sees it at about 35 pixels and guesses its shape (in one test chat 6 of 10 product
pictures had a loop or a hole the real product lacks). A stills test on a 9 mm product showed
that redrawing only a square around the product, enlarged to 1024x1024 beside the real photos,
fixed 4 of 4 pictures with a product fault.

Now a product flag is acted on by code (Julian: "A product flag is acted on by code"). On a
drawn starting picture, product shot or end picture, code boxes the product's main part, cuts a
square patch around it, has the picture model redraw the patch beside up to 3 real photos and
the look line, keeping the product's size and place, pastes it back with a soft edge and runs
the picture check again (`backend/agents/scene_agent/product_redraw.py`). The Producer cannot
skip it, it is told in the picture's answer, and when the product is still flagged it decides
as before. The redraw costs one picture call, a few box calls and one check; it uses none of
the run's picture tries and never blocks the ad.

It is for every product, not only small ones. Pictures that are not drawn (a plain shop photo,
the new-place path, the silent path) are not redrawn.

## Consequences

- A product flag that is not about the product's shape (a second copy drawn elsewhere) also
  starts a redraw that cannot fix it. Accepted: one picture call and one check (8 redraws cost
  $0.51 in one test ad).
- The redraw keeps the product's size; correcting size is not part of it.

## Turned down

- **Telling the Producer to redraw the picture**: it often filmed a flagged picture.
- **Redrawing the whole picture**: it loses a scene the check had no fault with.
- **Boxing the whole product, chain included** (the prototype's first try): the cut was mostly
  chain.
- **Leaving the look line out of the redraw**: a test redraw copied the photos' warm light and
  turned a silver product gold.
