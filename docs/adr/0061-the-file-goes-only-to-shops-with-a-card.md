# The file goes only to shops with a card; everyone else watches

Approved by Julian on Dec 24, 2026. [Spec #2083](https://github.com/Julian-Win-Stack/adforge/issues/2083), rules 1 to 6.

## What we saw

At least 9 of the 51 shops that got an ad from Julian pressed Download on its shared page, and none
saved a card. Of the 8 that signed up, 7 finished their free ad, 4 opened the offer and none saved a
card. The file is what shops want, and it was free.

## What we decided

- **One rule for who may download.** Whoever the founding offer offers a box to is locked: no card,
  not paid, or a failed charge. Staff, a shop with a card or a paid month, and everyone while the
  offer is off are open. So a locked shop always has a box to open.
- **In the app, Download stays** where it is. A press opens the offer box.
- **A shared link is watch only**, for anyone.
- **An ad staff sent to one shop keeps Download.** Until that shop has a card, a press offers two
  buttons: add a card, or make your own ad free first. Julian worried how it feels to be asked to pay
  before trying the app; the second button is the answer to that.
- **The browser's own save menus follow the same rule**, on every player of a video the Producer
  made.
- **A preview mark, behind a switch.** Every finished ad has a second file with see-through "AdForge
  preview" words across the whole picture. With the switch on, whoever is locked gets only that file,
  in the app and on links, and the server refuses them the clean one. Julian was not sure about the
  mark, so it is a switch on the Offer page, off at first, that acts at once on every ad.

A browser must receive a video to play it. Hiding buttons and menus stops neither a screen recording
nor a downloader add-on. The mark is what makes such a copy useless.

## What we turned down

- **Encrypted (DRM) video**: it doesn't stop recording in Chrome on a computer, and it needs a paid
  licence service.
- **A mark in one corner only**: a crop takes it off.
- **A lock with no card ask on the ads staff send**: the shop that wants the file would have no way
  to get it.
- **The clean file when a preview copy is missing**: the viewer waits for the copy instead.

## What would change our mind

Shops that press Download on a sent ad and still save no card, or that answer the ask with annoyance:
then those links become watch only too. Whether the mark
stays is Julian's to judge, by trying the switch.

## What it changes in the app

`backend/accounts/founding_offer.py` (`download_open`, `sees_preview`), `backend/accounts/api.py:Check`,
`backend/activity/shared_download.py`, `backend/chat/sharing.py`, `backend/chat/api.py`,
`backend/jobs/preview_copy.py`, `DownloadVideo.tsx`, `SharedDownload.tsx` and the Offer page.
