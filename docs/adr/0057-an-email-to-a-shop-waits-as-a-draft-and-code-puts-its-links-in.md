# An email to a shop waits as a draft, and code puts its links in

Approved by Julian on Dec 22, 2026. [Spec #2012](https://github.com/Julian-Win-Stack/adforge/issues/2012) · [ticket #2020](https://github.com/Julian-Win-Stack/adforge/issues/2020)

Two points changed on Dec 23, 2026: what the writer sees, and Julian's last 10 emails. See [ADR 0060](0060-julian-steers-a-draft-with-a-note-per-shop.md).

## What we saw

After making a shop's ads Julian looked up its email thread, shared each video, copied the links and
wrote the email by hand. Each email differs with what the shop said, so one fixed text doesn't fit.
He also remakes ads in new chats, so several chats can belong to one shop.

## What we decided

**Every email but the automatic reply waits on one page, To send, until he presses Send.**

- **A model writes the words, code puts in the links.** The model sees the thread, the rules from
  "How I write to shops", Julian's last 10 emails and what we know, and writes `[video link]` and
  `[their link]`. A draft with another link, or without one its rules need, is written again once,
  then shown with the reason and no Send. What Julian writes himself goes as he wrote it, and is
  never written over: when its ads change, or another email goes to the shop, it waits for him.
- **AdForge never picks between chats.** With two or more chats "Ready to send" for one shop he
  picks, with one press. While the shop's newest chat is not ready, an older one waits, unless
  the newest is "Already sent".
- **What should wait is worked out afresh each time** (`drafts.keep`): from the statuses, the
  threads and the finished ads, every 30 seconds and after each change. Only what can't be worked
  out is stored: the shop he picked for a chat, and a chat he left out.
- **At most once.** A draft is marked before it goes. If the mailbox can't say whether it went, the
  row stays, and sending again asks first, also after its words were changed. When the email turns
  up in the thread, the draft is done.
- **Send reads the thread first.** Nothing goes when the thread can't be read, when an email of the
  shop is not sorted yet (it may be a no), or on top of one Julian just sent by hand.

## What we turned down

- **Sending by itself**: only the automatic reply does ([ADR 0056](0056-one-automatic-email-only-and-code-decides-if-it-goes.md)).
- **Taking the newest ready chat**: Julian wants to be asked.
- **Letting the model write the links**: one wrong letter and the shop gets a dead link.
- **Storing each chat's thread**: chats are renamed and mailboxes connected later, and a stored match
  would be wrong from then on.

## What would change our mind

Drafts Julian rewrites most of the time, or a matching pass that takes more than a few seconds.

## What it changes in the app

`backend/outreach/chats.py`, `drafts.py`, `draft_writing.py` and `to_send_api.py`, the To send page
(`frontend/src/ToSend.tsx`), and the shop in a chat's top bar (`frontend/src/ChatShop.tsx`).
