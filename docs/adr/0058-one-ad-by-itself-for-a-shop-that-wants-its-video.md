# One ad by itself for a shop that wants its video, and code decides if it starts

Approved by Julian on Dec 22, 2026.

## What we saw

The automatic reply promises "I'll send your video here in this thread". Some shops then make their
own ad with their link; for the others Julian made it by hand, an hour or more later. Shops that are
interested but ask something first want the video too, and got no ad until he saw them.

## What we decided

**A shop that wants its video and hasn't started its own ad after 10 minutes gets 1 ad made for it.
The ad waits on To send. Nothing goes to the shop until Julian presses Send.**

- **The model says one more yes or no**: does a person at the shop want the video? In doubt, no. The
  four piles stay as they are, and so does the automatic reply
  ([ADR 0056](0056-one-automatic-email-only-and-code-decides-if-it-goes.md)): only a clear yes gets it.
- **Code decides if an ad starts** (`automatic_ads.py`): not after a no in any
  thread or a newer reply that says something else ("please hold off"), not once the
  shop signed up, got a video by email or has a chat staff made for it, and not while an email of it
  is unsorted. The last look and the start share one transaction that locks the shop's link, so
  Make my ad pressed at the same second comes before or after it.
- **One ad per shop, ever.** `AutomaticAd` is unique by the shop's email and outlives its chat.
- **The due time is saved** (`OutreachMessage.ad_due_since`), so a restart loses nothing.
- **It is a staff chat like one made by hand**, owned by whoever turned the switch on. AdForge
  answers it with the agent's own picks, the way test runs are answered, until staff write or press
  anything there. What it can't answer becomes a row on To send with the reason.
- **Never a guess at the product.** No product page found means no ad and a row that says so.
- **Off until Julian turns it on.** Turned off, shops still in their 10 minutes are let go for good.

## What we turned down

- **Sending the finished ad by itself**: he watches each one first.
- **A limit per day**: each shop gets one ad, and at most 4 are made at once.
- **A script on the machine** answering the chats, as test runs have: a restart would lose it.
- **An ad when staff move a reply to another pile**: moving one never starts or sends anything.

## What would change our mind

Many of these ads going to shops that sign up soon after their 10 minutes, or many that need a person.

## What it changes in the app

`backend/outreach/automatic_ads.py`, `sorting.py`, `to_send_api.py` and `tasks.py`, `staff_take_over`
in `backend/chat/api.py`, the switch on "How I write to shops" and the rows on To send. A waiting
deploy leaves a mark (`activity/touches.py:deploy_asks`), and no ad starts by itself for 3 minutes
after it.
