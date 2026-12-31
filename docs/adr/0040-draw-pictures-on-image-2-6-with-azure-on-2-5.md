# Draw pictures on gpt-image-2.6-sunburst, with Azure's money fallback on 2.5

Replaced in part by [ADR 0071](0071-draw-pictures-on-azure-first.md) (Dec 30, 2026): Azure has 2.6
now, and pictures are tried there first.

Approved by Julian on Dec 16, 2026 ("we just use 2.6 for default and use 2.5 as fallback on
azure").

Every picture purpose in `backend/gateway/catalog.py` that drew on `gpt-image-2.5-sunburst`
now draws on `gpt-image-2.6-sunburst` on OpenAI's own API, with the same sizes, quality,
prompts and steps. Azure has no 2.6 deployment, so the copy that draws a session's pictures
once OpenAI refused one for money stays on 2.5: it is always asked for
`catalog.AZURE_PICTURE_MODEL` (by `ADFORGE_AZURE_PICTURES_DEPLOYMENT` when set), and those
calls are recorded and priced under 2.5.

Why, from about 440 by-hand pictures on the same requests (Dec 14 and Dec 16):

- Product accuracy level: blind pairs 2.6 against 2.5 won 20 each, 9 ties.
- A thin part (a stand's rod) came out thinner, closer to real, on 2.6 in 8 of 8.
- A shop photo sent as a hint for how the product is used was followed 3 of 8 times on 2.6,
  0 of 11 on 2.5.
- Same price per million tokens (text in $5, picture in $8, picture out $30); about 29 s a
  1152x2048 high picture against 27 s.

Known minus to watch: when a drawing starts from a shop photo, 2.6 changed the framing in 5 of
6 by-hand pictures.

2.6's optional `complexity` setting is not sent (left out it means high), and 2.5 refuses it,
so Azure never gets it either. Going back is changing the catalog's names back; there is no
switch.

Turned down: a side-by-side replay on the prototype before switching (Julian: measured enough
already). What would change our mind: graded ads where 2.6's framing or product drawings come
out worse than 2.5's did on the same shops.
