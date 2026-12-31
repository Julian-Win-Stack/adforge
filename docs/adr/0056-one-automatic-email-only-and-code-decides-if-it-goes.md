# One automatic email only, and code decides if it goes

> Since Dec 30, 2026 a silent shop also gets one follow-up by itself:
> [ADR 0070](0070-a-silent-shop-gets-one-follow-up-by-itself.md). The rest holds.

Approved by Julian on Dec 22, 2026. [Spec #2012](https://github.com/Julian-Win-Stack/adforge/issues/2012) · [ticket #2019](https://github.com/Julian-Win-Stack/adforge/issues/2019)

## What we saw

A shop that answers "yes" to an outreach email waits hours or a day until Julian reads his inbox.
On the 191 real replies of Dec 22, about a quarter were a plain yes and half were machine replies.
A small model sorts them well (185 of 191 the same as by hand, with no reply wrongly called yes or
no), but one wrong automatic email to a shop that said no can't be taken back.

## What we decided

**The only email AdForge ever sends to a shop by itself is the reply to a clear yes.** It is sent
word for word as Julian wrote it, with the shop's own link and product put in by code. Every other
email waits as a draft until he presses Send.

The model answers one question, which pile the reply goes in. Code decides whether the email goes,
and every rule has to hold:

- The switch is on, and the reply came after it was turned on. It starts off, Julian turns it on
  once, and it is saved in the database, so no deploy, migration or restart changes it.
- The sorter said clear yes. A failed or refused sorting counts as anything else.
- Instantly's own label is not "not interested".
- The shop never said no, and never got the automatic reply, in this thread or another.
- Julian sent only his first email in the thread, before the yes. The thread is read again just
  before sending; when it can't be read whole, the reply waits.
- No email of the shop's, in any thread, is still to be sorted.
- All of the reply's words are here: Instantly can give only a part of an email.
- Nothing newer from the shop is a no or anything else.
- The product's name is known, when the words name it, and the shop's link is not switched off.

A clear yes that a rule stops becomes anything else, so it waits for Julian and the shop is not
dropped. A shop that said no gets nothing, and a yes from before the switch stays a clear yes. The
reply answers the yes itself, never a ticket robot's email that came after it.

**At most once beats at least once.** The thread is marked as answered before the email is sent. If
the mailbox can't say whether it went, it is not sent again and the developer is told. Only when it
surely didn't go is it tried again, for an hour.

## What we turned down

- **Letting the model decide to send, or write the email**: a wrong word would reach a shop with
  nobody looking.
- **Sending on Instantly's own "interested" label**: 19 of 64 were not a plain yes.
- **Waiting for the product search**: the reply goes at once, and the shop's page finds its product
  meanwhile.
- **A list to check the sorting first**: Julian didn't want one.

## What would change our mind

A shop that got the automatic reply and should not have, or many clear yeses that wait for Julian.

## What it changes in the app

`backend/outreach/sorting.py`, `automatic_reply.py` and `tasks.py`, staff's "How I write to shops"
(`frontend/src/ShopWriting.tsx`), and the pile on a shop's Activity row
(`frontend/src/ReplyPile.tsx`).
