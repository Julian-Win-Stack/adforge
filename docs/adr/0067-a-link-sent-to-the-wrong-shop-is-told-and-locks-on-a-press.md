# A link sent to the wrong shop is told to Julian, and locks only on his press

Approved by Julian on Dec 29, 2026. Adds to [ADR 0055](0055-a-shops-own-link-opens-its-account-without-a-password.md), whose "What would change our mind" happened.

## What we saw

On Dec 28, 2026 Julian answered two shops in Instantly's own reply box by reusing the email of a
third. He changed the product and the video's link; the third shop's start link stayed. One of
the two opened it the next day, was signed in to the third shop's account, saw its chat, ad and
email, and wrote in its chat. Links the app puts in an email are the shop's own; nothing looked at
the ones he types.

## What we decided

**The app tells, and he decides.** It never locks a link or sends an email by itself here, so a
fault can only show a wrong warning or miss one.

- **The catch** (`outreach/wrong_links.py`). Every 30 seconds the app looks through the emails
  Julian sent, from any connected mailbox, for another shop's start link. It emails staff and
  puts a line at the top of To send, once per email and link. It is a sweep after the emails are
  kept, so a fault in it never keeps an email out. Emails from before it was built are not looked at.
- **Another shop's** means: made for another thread, and none of the link's emails is the
  thread's shop's. Codes are compared exactly, and one that matches no link is left alone. A
  link that is only quoted from an earlier email of the thread is not a new one.
- **Lock this link**: the link asks for the shop's email before it opens. Three kinds of browser
  get in without: one that opened the link before the first wrong email went, one signed in to
  the link's account, and staff's. A browser that typed the right email is remembered in its
  session. Before that the page says nothing of the shop, and the open is not recorded as the
  shop's. A wrong email says "This link isn't yours." and staff are emailed the email typed, at
  most 5 a day per link: the app's mail has a daily limit that sign-ups need.
- A browser that is already signed in stays in, but can't set the account's first password in the
  app while the link is locked: the link to choose it is mailed to the account's email.
- **Unlock** is on the line. Dismiss takes the line away and leaves the lock; a wrong email on
  the locked link brings the line back, in case it was the shop.
- **Write the right-link email** has an email with the shop's own link wait on To send.
- **To send holds back an email** with another shop's start link, read from its words at each look.
- **A wrong video** gets the same line, with no lock: a video signs nobody in. Whose it is comes
  from its chat, else from the one shop it was emailed to before. The email in question never
  counts, since it would make the video look like the wrong shop's. With no one sure shop, nothing
  is said, and another address on the shop's own site is the same shop.

## What we turned down

- **Locking or sending by itself.** Faster while he sleeps, but a fault would shut a shop out or
  email it. He asked to be asked.
- **Asking every new browser for the shop's email**: it costs sign-ups on second devices.
- **A sign-in link emailed on each new device**: ADR 0055 turned it down.

## What would change our mind

A shop's account opened by a stranger between the warning and his press, or a real shop shut out by
a lock.

## What it changes in the app

`backend/outreach/wrong_links.py`, `link_owners.py`, `link_lock.py` and `api.py`,
`frontend/src/ToSend.tsx` and `StartPage.tsx`.
