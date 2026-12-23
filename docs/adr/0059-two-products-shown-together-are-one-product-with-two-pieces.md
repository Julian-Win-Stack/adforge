# Two products shown together are one product with two pieces

Approved by Julian on Dec 22, 2026.

## What we saw

A shop owner asked for one ad that shows two of the shop's garments worn together. The app holds one
product per chat, so it asked the owner to choose one.

## What we decided

**The second page joins the chat's one Product as a second piece** (`join_product_page`). Julian: "regard
it as a single product, but it's like a twin. So two product makes up one product."

- The photos the Producer picks from the second page become real Product photos, so every step that reads
  the product's photos reads both pieces. The page's words, facts and reviews are read beside the first's.
- An owner who has no link can send photos of the second item. Their words stand in for its page, and
  everything after that is the same.
- The Product card and look line are written again from both pieces. Lines of the card the owner corrected stay.
- `Product.joined_pages` records which photos are which piece. It is the only gate: with no joined page
  every request, prompt and answer is what it was.
- A shot of the person wearing the product is drawn from, and checked against, a real photo of each piece.
  A close shot names its piece in `product_photo` and uses that piece alone.
- **Every step a product gets runs once per piece, from that piece's own real photos.** Julian: "we need
  to treat both of the products as real products seriously. Otherwise, the product shape will change."
  - Before a redraw or a product check, the finder looks for each piece by its real photo. A piece that
    isn't in the picture gets neither, and the developers get a notice.
  - The redraw of a small product runs on each small piece in turn. For a joined product it also runs
    after a scene picture is drawn or edited, as those are the pictures that show both. The words name the
    piece and say the others stay as they are.
  - After a redraw or a fix, every piece the picture showed before it is asked about again, so a fix
    that spoils or loses another piece fails.
  - The redraw after a failed check, "fix only the product" and the part fix each take one piece: the one that
    failed, or the one named by its full name.
  - The picture check and the clip judge ask their product question once per piece, in the same words as
    for one product. One failed piece fails the picture or the clip, and the answer names it. What isn't
    about the product is asked once.
  - A request at its picture limit keeps one real photo of every piece before any piece sends a second.
- There is no limit on the number of pieces.
- Neither piece is called the main one, and there are no planning tips for pairs.

## What we turned down

- **A second item beside the product**, with its own kind, look line, checks and cast box: several times
  the code, and it had to build again for each item what a product already has.
- **Checking only the first piece**: Julian wants every product checked.
- **One question over both pieces**: in the test ad the clip judge set the second garment aside as styling
  and never judged it.
- **No redraw for a joined product**: the picture model changes the shape of a small garment as it does
  any small product.
- **Outfit tips for the Producer**: Julian expects them to confuse it and make worse plans.

## What would change our mind

Drawings that merge the two pieces although the look line describes each, or shops asking for pairs
that one person can't wear.

## What it changes in the app

`backend/jobs/joined_pages.py`, `backend/agents/join_product_page.py`, and the readers of
`joined_pages` in the card, look line, product photos, shots, worn portrait, picture
check and clip judge. `backend/agents/scene_agent/pieces.py` finds, redraws and checks each piece.
