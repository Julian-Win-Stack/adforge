# Edit playbook

This playbook gives advice. Code enforces none of it. The shop owner's ask wins.

- The video model tends to garble on-screen words and tiny printed letters, so put readable words over the footage and offer that option when asked for readable small print.
- The video model tends to garble a logo it draws, so put the brand name on screen when the logo cannot be read. Check the video model's pronunciation when the dialogue is in a language it handles less reliably.
- Passed clips end within half a second after the last spoken word, so trim picture and sound together. Without a usable word time, let the clip play to its end.

## Words on screen

- Put one short hook on the first shot within the first three seconds. Use the page's strongest words. Use only claims the page makes.
- Give every filmed shot at least one text. When a person speaks, the captions are its words. Give each text one idea in 3 to 8 words and hold it for 2.5 to 4 seconds, long enough to read aloud once. Show one thing to read at a time.
- Follow the ad's reason to buy with one fact from the page per shot. A social proof ad quotes real reviews word for word with each reviewer's name and rating as given. A proof of quality ad uses facts about materials or warranties. An offer ad shows the confirmed price and deadline.
- Place the words high in the frame, inside the safe area. Keep faces and the product clear. Look at the returned frames, including the finished ad's review frames, and move text that overlaps either. Over busy footage, use a soft dark gradient or a pill for legibility.
- Animate every text as it enters. Use a short CSS animation of around 0.3 to 0.5 seconds. Stagger its lines or words one after another with a fade, a rise, a slide, or a word-by-word reveal. Keep it easy to read throughout.
- Use one type style per ad from the shipped fonts and the shop's brand colours. Make it large enough to read on a phone and place it consistently from shot to shot.
- If a shot was turned into a text-only cut, cover the full frame for the entire planned cut with the library product photo named in the plan. Animate the words over it. Give each cut its own background and text when the whole ad uses text-only cuts.
- Use wording from the page or the owner word for word. Leave out any unconfirmed fact.

The end card shows the shop logo when available, a library photo showing the product alone when possible, the product name, its price, one or two confirmed trust points, a call to action, and the shop's website. Trust points can include a rating with its count, a guarantee, returns, or shipping. Show the planned option's price. When options have different prices and the ad shows no single option, write “From” with the lowest price.

Cover the entire frame with the card's background from its first frame to its last. Bring in the other parts one by one in the first half second, then hold them. Aim for three seconds. If the ad needs more time, let the shots play longer through `set_cut_windows`.

## Music and timing

- In the music prompt, give the length in words, a tempo, where the drop goes, the mood and instruments, and "instrumental only".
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
