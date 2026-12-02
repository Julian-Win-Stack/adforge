# Edit playbook

This playbook gives advice. Code enforces none of it. The shop owner's ask wins.

- The video model tends to garble on-screen words and tiny printed letters, so put readable words over the footage and offer that option when asked for readable small print.
- The video model tends to garble a logo it draws, so put the brand name on screen when the logo cannot be read. Check the video model's pronunciation when the dialogue is in a language it handles less reliably.

## Words on screen

- Put one short hook on the first shot within the first three seconds. Use the page's strongest words. Use only claims the page makes.
- Give every filmed shot at least one text. When a person speaks, the captions are its words. Give each text one idea in 3 to 8 words and hold it for 2.5 to 4 seconds, long enough to read aloud once. Show one thing to read at a time.
- Follow the ad's reason to buy with one fact from the page per shot. A social proof ad quotes real reviews word for word with each reviewer's name and rating as given. A proof of quality ad uses facts about materials or warranties. An offer ad shows the confirmed price and deadline.
- Place the words high in the frame, inside the safe area. Keep faces and the product clear. Look at the returned frames, including the finished ad's review frames, and move text that overlaps either. Over busy footage, use a soft dark gradient or a pill for legibility.
- Animate every text as it enters. Start on a beat when there is music. Use a CSS entrance of about 0.3 to 0.5 seconds and stagger the lines or words with a fade, a rise, a slide, or a word-by-word reveal. Once the words settle, hold them still for reading.
- Use the shop's brand colours and logo when available. Use at most two shipped fonts and two or three text sizes for the ad. Make the words large enough to read on a phone and place them consistently from shot to shot.
- If a shot was turned into a text-only cut, cover the full frame for the entire planned cut with the library product photo named in the plan. Animate the words over it. Give each cut its own background and text when the whole ad uses text-only cuts.
- Use wording from the page or the owner word for word. Leave out any unconfirmed fact.

The end card shows the shop logo when available, a library photo showing the product alone when possible, the product name, its price, one or two confirmed trust points, a call to action, and the shop's website. Trust points can include a rating with its count, a guarantee, returns, or shipping. Show the planned option's price. When options have different prices and the ad shows no single option, write “From” with the lowest price.

Cover the entire frame with the card's background from its first frame to its last. Bring in the other parts one by one in the first half second, then hold them. Aim for three seconds. If the ad needs more time, let the shots play longer through `set_cut_windows`.

## Music and timing

- The track can come back long. Trim it with a fade, without looping it, so it ends by the end of the video.
- "No music" means no music.
- Measure the beat in the track you get back. It can drift from the tempo you asked for.
- Land section changes on strong beats and the big moment on the drop.
- Plan shot lengths as counts of beats.
- A talking shot starts its first word within about 0.15 seconds of the cut.

## Cutting

For filmed shots, use `set_cut_windows` before the first join. Stay inside the clean seconds reported by each scene agent. Check the clip start and end and the actual time each shot plays in the returned timeline. If a beat or whole-word adjustment moves a boundary outside the clean footage or leaves too little time to read the words, adjust the window.

- Start when the action is already moving. Trim away time spent getting the camera or the action going. End when the action lands, before it drifts.
- Keep at least 2 clean seconds per shot. The opening hook alone can use 1.5 seconds. Leave enough time to read each shot's words once. If the opening runs short, shorten its words to fit.
- Use one continuous window per clip. Use hard cuts between shots, with a clear change of framing. Several short pieces of the same clip make one view look broken.
- With music, slide the start and end within the clean footage so cuts land on beats. Keep spoken words whole. If a beat would split a word, use the nearest beat in a gap. If no beat leaves enough clean footage and time to read the words, keep the clean, readable cut off the beat.
- Trim picture and sound together. When the last word has a usable time, leave up to half a second of clean footage after it. Otherwise use the clean end of the shot.

If the clean part is shorter than planned, use these steps in order:

1. Shorten the shot to its clean footage and let a neighbouring shot play longer. This uses the clips you already have. Do this when the short shot has at least 2 clean seconds, its words can still be read once, and the neighbour has spare clean footage.
2. If a neighbouring shot cannot make up the time, add a shot with `add_scene` and send it to its scene agent. Choose a new view that serves the ad's reason to buy and differs from every shot already in this ad.
3. Film the shot again with `start_scene_agent` as the last option. Go straight to this when the problem is in the moment the shot was made to show, the product looks wrong, a cut would leave under 2 clean seconds or cut its words short, or the fix would take several quick cuts.

After the owner says go, make these choices and report the changes once with the videos. Keep the ad at the planned length and the end card at its own length.

## Putting clips together

- Use one line of high-contrast captions inside the safe area.
- When you cut clips with no wanted speech into windows, turn off their own sound and play one music bed across them.
- Keep sound playing forward.
- The video model invents mumbled speech when no one talks. Replace it with quiet room sound when that fixes it.
- Tell the owner only what failed and how you fixed it.
- Fix what you can by changing trims, order, text or music and joining again. Follow Cutting for a problem with the footage.
- Take care of both picture and sound at a cut. Keep the place consistent and let the music run across it.
