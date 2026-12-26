# Edit playbook

This playbook gives advice. A line that code checks says so.

## Reminders

- Keep words clear of faces, the product and app controls.
- Cut after the action lands and before the picture drifts.
- Land cuts on beats when that keeps spoken words whole.
- Cut to an end card with the product, price and call to action.

## Editing and review

- The video model tends to garble a logo it draws, so put the brand name on screen when the logo cannot be read. Check the video model's pronunciation when the dialogue is in a language it handles less reliably.
- Passed clips end within half a second after the last spoken word, so trim picture and sound together. Without a usable word time, let the clip play to its end.

## Words on screen

- Give each text one idea in 3 to about 6 words, two lines at most. Let it play for 2.5 to 4 seconds, long enough to read aloud once. Give viewers one thing to read at a time.
- Which shots get a line follows the on-screen words advice given with the plan and the words page.
- Use page facts where they help the ad's reason to buy. For social proof, quote a real review word for word and include the reviewer's name and rating as the page gives them. For quality, use material or warranty facts. For an offer, show the price and deadline.
- Size the words to be read on a phone. These are CSS font sizes on the 1080 by 1920 frame, and nothing goes under 60 px.

| Words | Size | Letters a centred line holds |
| --- | --- | --- |
| Opening line | about 96 px | about 17 |
| Every other full line | about 80 px | about 20 |
| Small label (a time, a place) | about 64 px | about 25 |

- When a line has no room at its size, try these in order.
  1. Break it onto two lines.
  2. Move it to another clear spot or another moment of the same shot.
  3. Say it in fewer words. The owner's own lines and a quoted review keep every word.
  4. Put it on the next shot, though it was planned for this one.
  5. Only last, make it smaller, never under 60 px.
- Look at where the product and faces are in this shot and put the words in its clear area. There is no fixed place: near the top is the face in a portrait shot, and the middle is often the product.
- Let words sit on the product only when it fills almost the whole frame and there is no other place. On a smaller product they hide what the ad sells.
- The product or the camera can move during a shot. Use a place the product never reaches while the words are on, or show the line at a time in the shot when that place is clear.
- Animate each entrance with CSS for about 0.3 to 0.5 seconds. Land on a beat when there is music and stagger the words or lines within a text. Keep the text still after it lands so it is easy to read.

| Text | Entrance | In (s) | Hold (s) | Out (s) |
| --- | --- | --- | --- | --- |
| Hook | Words rise from behind an edge 0.09 apart, or arrive on a beat at 115% and settle at 100% as a blur clears | 0.45 | 2.5 to 3 | 0.22, rising and fading |
| Product fact | The line rises from behind an edge | 0.45 | Time to read aloud once plus 0.5 (2.5–3.5) | 0.22 |
| Key word | An underline draws in, or the word changes colour. Use once per ad | 0.3, starting 0.5 after the line lands | With its line | With its line |
| Trust badge | A pill fades in as it grows from 90% to 100% | 0.3 | 2 to 4 | 0.2 |
| Review | The card rises, the stars appear one by one, then the quote arrives | 0.45, stars 0.06 apart, quote 0.35 later | Word count divided by 3 plus 1, about 3 to 4 | 0.25 |
| Regular price | The line rises like a product fact | 0.4 | At least 2 | 0.22 |
| Confirmed live sale price or offer | Strike through the old price, land the new price on a beat, then show the terms | All visible within 1.5 | At least 2 | 0.25 |

- Let text rise into view inside a box that hides anything outside it. Use a plain fade when the reveal does not fit.
- Let text leave faster than it arrived.
- Ease the motion as it lands. Avoid bouncing, glowing, particles, shaking, colour-split glitches, spinning, stock lower-thirds and emoji clutter.
- Use CSS keyframes and delays on the ad clock.
- Use the product-photo colours first and keep the shop's logo. Choose the website's colours only when they show a real brand colour. A white, black and grey website alone gives no brand colour. Use at most two shipped fonts and two or three sizes per ad. Keep placement consistent across shots.
- When cropping a product photo on the words page, keep the full printed design and lettering in view. Cropped lettering can read as a misprint.
- Use a soft dark gradient or a pill behind text over busy footage.
- Leave unconfirmed details such as a sale price or size off.

### End card

- The app puts the end card on the ad after the last scene: the shop logo, a product photo, the product name, your fact line, the price, the rating, a Shop now button and the shop website, whichever the ad has. Write only the words over the scenes.
- Give the card one short line of fact from the page, with the ad's saved look in view (`end_card_line`).
- Choose the card's product photo on every ad (`end_card_photo`). It is the last thing the viewer sees, so look at the shop's real photos and take the one that shows the whole product best: from the front, in this ad's option and colour, easy to read at card size, with no words, arrows or panels added over it. When none is just like that, take the nearest one. Make a card photo only when the owner asks for one the shop doesn't have, or when no photo of the product may be shown.
- Change any other part of the card only when the owner asked for it with change_end_card, quoting their words. A line about how the film ends ("end on the product and the shop name") is about the last shot, and the card already shows the product and the shop.
- When the ad has no bigger moment, ask for the music to lift on the end card and put the cut on that beat.

## Cutting

- Stay within the clean seconds reported by the clip check.
- Start when things are already moving. Skip the moments when a hand or camera is getting going.
- End when the action lands, before it drifts. Slide the trim window to keep the key moment on screen before moving a cut or refilming.
- Use at least 2 clean seconds per shot, or 1.5 seconds for the opening hook.
- Hold each shot long enough to read its text once.
- The join keeps each music-only cut where you kept it and does not move it to a beat. To land a cut on a beat, choose its window yourself within the clean time.
- Keep each shot in one continuous piece. Several quick cuts within the same view look broken.
- When a clip's clean part is shorter than planned, work in this order.
  1. Play the shot shorter and let a neighbour with spare clean footage play longer. Use this when the short shot still has 2 clean seconds and enough time to read its text once.
  2. If no neighbour has spare footage, use `add_scene` and film a different view that serves the ad's reason to buy. Use a view the ad does not already show.
  3. Refilm as the last resort. Go straight to refilming if the problem falls in the moment the shot exists for, the product looks wrong, the shot or its text would play too briefly, or the fix would need several quick cuts.
- When the owner named a length, finish at it by adjusting the shots within their clean seconds.
- When the owner says the product itself looks wrong in a scene, the cause is usually the look line, because code adds it to every drawing of the product, so the same wrong part comes back in every redraw until the line is fixed. That is why the filing's `product_looks_wrong` box at yes hands you the look line and the real photos, and why `check_product_look` comes before the scene is redrawn: compare the parts with the real photos and name only the wrong ones, or say the look line is right and what must change in the picture.

## Music and timing

- The track can come back long. Trim it with a fade, without looping it, so it ends by the end of the video.
- Measure the beat in the track you get back. It can drift from the tempo you asked for.
- Land section changes on strong beats and the big moment on the drop.
- Plan shot lengths as counts of beats.
- Keep words whole. If a beat would split a word, use the nearest beat in a gap.
- A talking shot starts its first word within about 0.15 seconds of the cut.

## Putting clips together

- Use one line of high-contrast captions inside the safe area.
- Use hard cuts between shots.
- Prefer one continuous shot. When you cut, cut on an action with a clear change of framing.
- When you cut clips with no wanted speech into windows, turn off their own sound and play one music bed across them.
- Keep sound playing forward.
- Fix at the cheapest level. Re-join first by changing trims, order, text or music, then refilm one shot, then make a new plan if necessary.
- Take care of both picture and sound at a cut. Keep the place consistent and let the music run across it.
