# Edit playbook

This playbook gives advice. Code enforces none of it. The shop owner's ask wins.

## Five reminders

- Put a short hook on the first shot using the page's words.
- Keep words clear of faces, the product and app controls.
- Cut after the action lands and before the picture drifts.
- Land cuts on beats when that keeps spoken words whole.
- Cut to an end card with the product, price and call to action.

## Editing and review

- The video model tends to garble on-screen words and tiny printed letters, so put readable words over the footage and offer that option when asked for readable small print.
- The video model tends to garble a logo it draws, so put the brand name on screen when the logo cannot be read. Check the video model's pronunciation when the dialogue is in a language it handles less reliably.
- Passed clips end within half a second after the last spoken word, so trim picture and sound together. Without a usable word time, let the clip play to its end.

## Words on screen

- Put one short hook on the first shot within the first 3 seconds. Use the page's strongest words and make only claims the page supports.
- Give each text one idea in 3 to 8 words. Let it play for 2.5 to 4 seconds, long enough to read aloud once. Give viewers one thing to read at a time.
- Say less than the picture. Use a line for the feeling or what the picture cannot say. The facts and price can wait for the end card.
- Use page facts where they help the ad's reason to buy. For social proof, quote a real review word for word and include the reviewer's name and rating as the page gives them. For quality, use material or warranty facts. For an offer, show the price and deadline.
- Place words near the top where they clear faces and the product. Keep every word and end-card part between 285 and 1540 pixels from the top of the 1920-pixel frame and inside the tool's side limits. This clears app controls and captions and fits the 4:5 feed crop. Check the returned frames and move anything that covers a face or the product or sits beyond those limits.
- Animate each entrance with CSS for about 0.3 to 0.5 seconds. Land on a beat when there is music and stagger the words or lines within a text. Keep the text still after it lands so it is easy to read.

| Text | Entrance | In (s) | Hold (s) | Out (s) |
| --- | --- | --- | --- | --- |
| Hook | Words rise from behind an edge 0.09 apart, or arrive on a beat at 115% and settle at 100% as a blur clears | 0.45, with the first word appearing 0.1 to 0.3 into the ad | 2.5 to 3, until the next text | 0.22, rising and fading |
| Product fact | The line rises from behind an edge | 0.45 | Time to read aloud once plus 0.5 (2.5–3.5) | 0.22 |
| Key word | An underline draws in, or the word changes colour. Use once per ad | 0.3, starting 0.5 after the line lands | With its line | With its line |
| Trust badge | A pill fades in as it grows from 90% to 100% | 0.3 | 2 to 4 | 0.2 |
| Review | The card rises, the stars appear one by one, then the quote arrives | 0.45, stars 0.06 apart, quote 0.35 later | Word count divided by 3 plus 1, about 3 to 4 | 0.25 |
| Regular price | The line rises like a product fact | 0.4 | At least 2 | 0.22 |
| Confirmed live sale price or offer | Strike through the old price, land the new price on a beat, then show the terms | All visible within 1.5 | At least 2 | 0.25 |

- Let text rise into view inside a box that hides anything outside it. Use a plain fade when the reveal does not fit.
- Let text leave faster than it arrived.
- Ease the motion as it lands. Avoid bouncing, glowing, particles, shaking, colour-split glitches, spinning, stock lower-thirds and emoji clutter.
- Use CSS keyframes and delays on the ad clock. The page takes no script. The app draws spoken captions separately.
- Use the product-photo colours first and keep the shop's logo. Choose the website's colours only when they show a real brand colour. A white, black and grey website alone gives no brand colour. Use at most two shipped fonts and two or three sizes per ad. Size the opening line at about 6% of the frame height (115 px on a 1920 px frame) and later lines at about 3% (60 px). Keep placement consistent across shots.
- When cropping a product photo on the words page, keep the full printed design and lettering in view. Cropped lettering can read as a misprint.
- Use a soft dark gradient or a pill behind text over busy footage.
- Use wording from the page or the owner verbatim. Leave unconfirmed details such as a sale price or size off.

### End card

- Choose the words and end card with the ad's saved look in view. A loud price can break the mood of a quiet ad.
- Show the shop logo when available, a product photo (the product alone when there is such a photo), the product name and price, one or two trust points from the page, a call to action and the shop website. Trust points can include the rating and count, a guarantee, returns or shipping.
- Use the planned option's price. If options have different prices and the ad shows no single option, use “From” with the lowest price.
- Cover the entire frame with the background for the entire card. Cut straight to it on a strong beat, without a crossfade.
- From the cut, fade the product photo in and scale it from 94% to 100% over 0.45 seconds. Drop the logo in at 0.05 seconds over 0.4 seconds. Starting at 0.15 seconds, bring in the name, fact line, price, trust points, button and website in that order, 0.06 seconds apart, each rising over 0.4 seconds. Everything should be on screen by about 0.85 seconds.
- Make one late move while the card is being read. Sweep a soft band of light across the photo once from about 1.1 to 1.8 seconds, then hold everything still.
- When the ad has no bigger moment, ask for the music to lift on the end card and put the cut on that beat.
- An ad planned at 20 seconds or less has a 2.4-second end card by default and can use 2 to 2.5 seconds. A longer ad defaults to 3 seconds and can use 2 to 4 seconds. If the edit runs short, give the shots more time with `set_cut_windows`.

For a 1080 × 1920 frame, this layout centres each part in the 285-to-1540-pixel band. Choose a background from the product-photo colours that fits the ad's look and use the shipped fonts.

| Part | Top (px) | Size (px) | Look |
| --- | --- | --- | --- |
| Logo | 290 | 200 wide | The shop's own file |
| Product photo | 520 | 520 × 520 | Rounded corners and a soft shadow |
| Name | 1075 | 68 text | Bold serif |
| One page fact, when confirmed | 1168 | 32 text | Grey sans serif |
| Price | 1212 | 60 text | Bold serif |
| Trust points | 1298 | 30 text | Sans serif |
| Call-to-action button | 1362 | 440 × 80 | Dark pill with light bold 36 px sans serif |
| Website | 1462 | 32 text | Grey sans serif |

Read the words-page findings before joining. Fix a missing end-card product photo or known price, and text without an entrance animation. The join can still go ahead if a finding remains.

## Cutting

- Stay within the clean seconds reported by the clip check.
  <!-- Old path: - Stay within the clean seconds the scene agent reported. -->
- Start when things are already moving. Skip the moments when a hand or camera is getting going.
- End when the action lands, before it drifts. Slide the trim window to keep the key moment on screen before moving a cut or refilming.
- Use at least 2 clean seconds per shot. Use 1.5 seconds only for the opening hook.
- Hold each shot long enough to read its text once.
- With music, move the cut within the clean time to land on a beat.
- Keep each shot in one continuous piece. Several quick cuts within the same view look broken.
- When a clip's clean part is shorter than planned, work in this order.
  1. Play the shot shorter and let a neighbour with spare clean footage play longer. Use this when the short shot still has 2 clean seconds and enough time to read its text once.
  2. If no neighbour has spare footage, use `add_scene` and film a different view that serves the ad's reason to buy. Use a view the ad does not already show.
     <!-- Old path:   2. If no neighbour has spare footage, use `add_scene` and have its scene agent film a different view that serves the ad's reason to buy. Use a view the ad does not already show. -->
  3. Refilm as the last resort. Go straight to refilming if the problem falls in the moment the shot exists for, the product looks wrong, the shot or its text would play too briefly, or the fix would need several quick cuts.
     <!-- Old path:   3. Film again with `start_scene_agent` as the last resort. Go straight to it if the problem falls in the moment the shot exists for, the product looks wrong, the shot or its text would play too briefly, or the fix would need several quick cuts. -->
- After the owner's go, make the edit decisions and report them once with the finished videos. Finish at the ad's planned length by adjusting the shots within their clean seconds. Keep the end card at its chosen length.

## Music and timing

- The track can come back long. Trim it with a fade, without looping it, so it ends by the end of the video.
- "No music" means no music.
- Measure the beat in the track you get back. It can drift from the tempo you asked for.
- Land cuts on beats, section changes on strong beats and the big moment on the drop.
- Plan shot lengths as counts of beats.
- Keep words whole. If a beat would split a word, use the nearest beat in a gap.
- A talking shot starts its first word within about 0.15 seconds of the cut.

## Putting clips together

- Use one line of high-contrast captions inside the safe area.
- Use hard cuts between shots.
- Prefer one continuous shot. When you cut, cut on an action with a clear change of framing.
- When you cut clips with no wanted speech into windows, turn off their own sound and play one music bed across them.
- Keep sound playing forward.
- The video model invents mumbled speech when no one talks. Replace it with quiet room sound, or refilm.
- Tell the owner only what failed and how you fixed it.
- Fix at the cheapest level. Re-join first by changing trims, order, text or music, then refilm one shot, then make a new plan if necessary.
- Take care of both picture and sound at a cut. Keep the place consistent and let the music run across it.
