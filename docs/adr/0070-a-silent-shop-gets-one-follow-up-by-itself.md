# A silent shop gets one follow-up by itself

Approved by Julian on Dec 30, 2026. [Spec #2174](https://github.com/Julian-Win-Stack/adforge/issues/2174). It changes one sentence of [ADR 0056](0056-one-automatic-email-only-and-code-decides-if-it-goes.md): the reply to a clear yes is no longer the only email AdForge sends to a shop by itself.

## What we saw

Many shops watch their video ad and say nothing. The follow-up to them waited 3 days and then for
Julian to press Send. He wants it sent while the ad is fresh: "It must be done automatically."

## What we decided

**A shop that is silent after its video email gets one follow-up by itself, ever.** It goes 2 hours
after the shop first watched, or 3 days after the email when it didn't watch. The words are fixed,
Julian's own, with lettered answers and no link, shop name or product. No model writes them or
decides anything; code decides when it goes, and every rule has to hold:

- The switch is on, and the video email went after it came on. **It starts on** (Julian: "switch it
  on after building it. i will switch it off later"), unlike the other two switches.
- The shop, at any address with the same site, wrote nothing in any thread, answered nothing under the video, never said no, and didn't
  open its app link, make an account or save a card. Its email didn't bounce.
- Julian wrote nothing after the video, and no other email to the shop waits on To send.
- It is 8 AM to 5 PM at the shop. Its store says where it is, else its address ending; with neither,
  the time of day it last wrote is used.
- Its inbox has room today: 35 emails in all from an Instantly inbox, 30 from a Gmail account,
  everything counted, and what the campaigns may still send today counted as sent.
- Its threads were read again just before. A mailbox that can't be read means wait.

**Follow-ups come before cold emails** (Julian: "because follow ups could be sent from only that
specific account", while a cold email can go from any inbox). Instantly's daily limit of an inbox
counts only its campaigns' emails, so AdForge lowers it for the day to what the follow-ups leave of
the 35, before the campaigns use it up, and puts it back the next day or when the switch goes off.
Emails sent by hand from that inbox count too. Within the day the limit only goes down, also when a
shop answers and needs no follow-up any more.
The old limit is kept in our database before Instantly is asked, so it comes back after a crash or a
failed call too, tried every 5 minutes. A limit Julian changed by hand meanwhile stays his. When the
campaigns already used the room, or Instantly refuses the change, the rest go first the next day.

**At most once beats at least once**, as in ADR 0056: it is kept as being sent before it goes, and
one that may have gone is never sent again by itself; the developer is told. One that couldn't go
for 2 days after it was due waits on To send as before, so no shop is dropped in silence.

## What we turned down

- **Letting the model write it**: nobody reads it before it goes.
- **Going at once when the video ends**: it would read as being watched.
- **Following up shops emailed before the switch came on**: the deploy itself would send a pile.
  They get the draft on To send.
- **Counting the day's emails from our own records only**: Instantly's campaigns send from the same
  inboxes, so the mailbox itself is asked.

- **At most 5 follow-ups a day from one Instantly inbox**, the room its campaigns' 30 leave: one
  inbox had 10 emails sent by hand on Dec 29, and 5 follow-ups waiting on Dec 30.

## What would change our mind

Shops that answer the follow-up with annoyance, or one sent to a shop that had already answered.

## What it changes in the app

`backend/outreach/automatic_follow_up.py`, `inbox_limits.py`, `shop_time.py`, `silence.py`, `drafts.py`, the switch on
"How I write to shops" (`frontend/src/ShopWriting.tsx`), and the shop's Activity row and panel.
