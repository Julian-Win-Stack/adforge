# The app places the end card

Approved by Julian on Dec 20, 2026. [Spec #1986](https://github.com/Julian-Win-Stack/adforge/issues/1986) · follows [spec #1981](https://github.com/Julian-Win-Stack/adforge/issues/1981)

## What we saw

Spec #1981 handed the Producer the app's example end card as HTML and told it to keep the card
and change a part only when the owner asked. On Dec 20, 24 of 30 end cards made with the GPT 6.3
Astra Producer came out bare (a photo and one name, or a logo and a photo). Keeping the card
meant typing about 3,000 characters back; dropping it meant typing less. In all 16 chats with
bare cards the Producer named the owner's first-message line about how the film ends ("End on
the ring and the shop name") as the owner's request to drop parts. The reminder to put dropped
parts back fired 31 times and was followed 0 times. In 9 of 18 chats the Producer wrote its own
card before the example reached it, and one ad never got the example. The card had no fact line
on any of the 30 ads, because nothing wrote `Job.end_card_line`.

## What we decided

The app puts its card on every ad. The Producer writes only the words over the scenes and one
short fact line; the stored and drawn page is its words plus the app's card with the ad's saved
changes. Anything it times to the end card is left out, and the answer says so. A part of the
card changes only through `change_end_card` with the owner's words, checked as words the owner
typed. Code never judges whether those words are a good enough reason (Julian, Dec 20: not too
strict). The one change without the owner's words fills a card that has no product photo with
a picture the Producer made. Ads whose words page was written earlier keep their typed card.

This is a refusal on a matter of taste: a card change without the owner's words is turned down.
Julian chose it on Dec 20, 11:24 AM PT, over "Only fix the words", with the evidence above.

## What we turned down

- Telling the Producer more firmly (spec #1981's way): it was told and still dropped parts.
- Judging whether the owner's words really ask for the change: Julian wants no over-rejection.

## What would change our mind

Owners asking for card changes the parts can't express often enough that the whole-card path
becomes the usual one, or real ads where the app's card looks worse than the Producer's.

## Changed on Dec 25, 2026: the Producer names the photo

[Spec #2128](https://github.com/Julian-Win-Stack/adforge/issues/2128), approved by Julian. Of 154
end cards made Dec 20 to 23, 25 showed a weak photo (a back label, a chart, a collage), because
the app picked by size and page order and the Producer could not change it without the owner's
words. Asked by Julian for a better photo, the Producer set one on the first try in 5 of 5 chats.
So the photo is now the Producer's to name on every ad, a photo the owner asked for still wins,
and the app's own pick, for when none is named, goes by what the photo shows. Every other part of
the card stays as decided above. Its own pick is the best real photo the shop has, never a drawing
(Julian, Dec 26: a drawn product can come out wrong); it draws one only when the owner asks for a
photo the shop lacks, or when no photo may be shown. The same spec draws the card on a page of its own: 8 of the 154
cards had been narrowed by the Producer's caption styles.

## Changed on Jan 2, 2027: a weak rating stays off the card

Decided by Julian on Dec 25, 2026. A shop's end card printed "1.5 · 2 reviews". The card now shows
the page's rating only at 4 of 5 or better from 5 reviews or more, by code
(`backend/jobs/selling_facts.py:strong_rating`); the two numbers are an untested guess he accepted.
The owner's words win either way: hiding the rating takes it off, putting it back shows it however
weak it is. The Producer still reads the rating as a page fact.

## What it changes in the app

`backend/jobs/end_card_example.py:app_card`, `backend/agents/producer_words.py:WriteWordsPage`,
`backend/agents/end_card_tool.py:ChangeEndCard`, `backend/jobs/ad_words.py:card_by_app` and
`findings_for`, `Job.end_card_changes`, `Job.end_card_photo`. The left-out reminder and its `end_card_parts_left_out`
notice are removed.
