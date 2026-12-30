# Tell the Producer the music's beats and let it pick every cut

Decided by Julian on Dec 29, 2026. [Spec #2160](https://github.com/Julian-Win-Stack/adforge/issues/2160).
Adds to [ADR 0028](0028-silent-clips-play-to-the-kept-end.md), which stays: the music never moves a cut.
Amended by [ADR 0069](0069-tell-the-clothes-ad-longer-shots-and-keep-the-apps-floor.md): the Producer is now told that no shot plays under 1.5 seconds. The 1
second below is the app's own floor.

## What we saw

Clothes got a try-on as idea 1: one person in one room, 5 or 6 scenes, eyes on the clothes, a line
on nearly every scene. Julian found the ads rushed, cheap and robotic. He asked for an ad that shows
the beauty of the piece, with the cuts on the music's beats. Two things stood in the way. The Producer
was never told where the beats are, so its cuts missed them by about 0.1 to 0.2 seconds. And a
filmed shot could not play for less than 2 seconds (1.5 for the opening).

A prototype made one ad for each of 5 real clothes pages. All 40 cuts landed on a beat, and Julian
found the new ad better on at least 4 of the 5.

## What we decided

- **The app finds the beats and tells them. The Producer picks every cut.** The beats are found once
  for each track and kept with it. The Producer is told them when the music and every clip are ready,
  before it cuts. The answer to its cut says how far each cut is from the nearest beat. No code moves,
  snaps or refuses a cut for a beat.
- **Only the clothes ad does this.** Its shots may play for 1 second, and a cut that trims the key
  moment is kept and said. Every other ad keeps its shortest window and its key-moment check.
- **The clothes ad takes the try-on's place in new chats.** It is idea 1 and the agent's pick when the
  page sells clothes a person wears. The owner's words still decide.
- **A try-on stays a try-on.** An idea saved as one keeps its mark, its notes and its cutting rules,
  because words already sent stay as they were
  ([ADR 0026](0026-keep-the-producer-conversation-append-only.md)).

## What we turned down

- **Code that puts the cuts on the beats.** The Producer would choose a cut for the movement in the
  clip and code would then undo it.
- **A check that refuses a cut off the beat.** The Producer is told the distance and can move the cut.
- **Rewriting the try-on's words in place**, as the prototype did. It would change what older chats
  were already told, and send the cutting note to ads that are finished.

## What would change our mind

Clothing shops liking the older ad better: send the try-on's note before the ideas again, and new chats
make try-ons. Keep the clothes ad's closing in `picture_rules.py:OLD_BEFORE_IDEAS_ALL`, so chats
already told about it still read the same. Or ads whose cuts still miss the beat after the Producer was told.

## What it changes in the app

`backend/jobs/clothes_ad.py` and `clothes_ad_notes.py` (what the ad is and its words),
`backend/jobs/ad_beats.py` (the beats), `backend/agents/beat_note.py` (telling them) and
`backend/agents/producer_cuts.py` (the cuts and how they landed).
