# A person asks for the card, in every offer box

Approved by Julian on Dec 25, 2026. [Ticket #2114](https://github.com/Julian-Win-Stack/adforge/issues/2114),
and his video beside the note, [ticket #2116](https://github.com/Julian-Win-Stack/adforge/issues/2116).

## What we saw

Shops want the video file and still don't add a card ([ADR 0061](0061-the-file-goes-only-to-shops-with-a-card.md)):
at least 9 of the 51 shops Julian sent an ad to pressed Download and none saved a card; of the 8 that
signed up, 4 opened the offer box and none saved a card. The box was a price list with no face, from
a company nobody knows. Julian reads that as a trust problem, not a price problem.

## What we decided

- **Julian asks, in his own words.** The offer box opens with a short note from him, above the
  headline: who he is, why he asks, what the shop gets from him.
- **The reason is the startup program, not the money.** He needs 10 paying shops to get into one. It
  is true, and it explains why somebody he never met is asked for a card.
- **A shop for which the price is a problem is told to email him for a discount.** The note says
  there is one; how much is his reply's to say. Few will ask, and he doesn't mind those who do.
- **At every offer place**, not only at the Download press: See pricing, the out-of-ads stop, a sent
  ad's page and the pay link. We first wanted it at Download only, to keep the other boxes short; but
  the shop trusts us no more in those, so length was the wrong thing to save.
- **Not after a failed charge.** That shop already said yes.
- **His words are saved, not in the code.** Staff edit one note for before launch and one for after
  on the Offer page. An empty note draws nothing.

- **His video plays beside the note, with no sound, once.** A moving face is what gets it noticed;
  a video that talks by itself makes people close the page. It stops on its last frame, where he
  smiles, and never loops.
- **Sound only on a tap**, which opens it large from the first second. Once heard to the end nothing
  is drawn on that last frame, not even "Play again".
- **Captions are in the file.** He adds them before he chooses it, so the app draws none.
- **The tap is the honest number.** The Offer page counts who saw the box, and who tapped, heard half
  and heard it all. Silent play is named "played with no sound", never "watched": the page started it.

## What we turned down

- **Pity** ("please help me, I'm struggling"): it asks for a favour where he offers work.
- **Naming bigger companies that ask the same, or the startup program**: neither helps a shop decide,
  and both invite doubt.
- **A printed discount number**: every shop would take it. A shop that writes gets its price in his
  reply.
- **A line saying the program is why the price is so low**: Julian took it out.

## What would change our mind

Shops that read the note, or hear the video, and still save no card. Then the doubt is about the ads or the price, and the
note only makes the box longer.

## What it changes in the app

`OfferSettings.before_founder_note` and `after_founder_note`, `founding_offer.py:_box`,
`frontend/src/OfferBox.tsx` and the Offer page.
For the video: `FounderVideo`, `accounts/founder_video.py`, `activity/founder_video.py` and
`frontend/src/FounderVideoTile.tsx`.
