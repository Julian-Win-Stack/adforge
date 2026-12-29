# A shop's own link opens its account without a password

Approved by Julian on Dec 22, 2026. [Spec #2012](https://github.com/Julian-Win-Stack/adforge/issues/2012) · [ticket #2016](https://github.com/Julian-Win-Stack/adforge/issues/2016)

## What we saw

A shop that says yes to an outreach email has to sign up, choose a password and confirm its email
before it can make an ad. Each of those is a place to stop, and Julian can't see which shops
opened the link and left.

## What we decided

Each shop that replies gets one link, `/start/<token>`. The page has its product and email filled
in and one button. Pressing it makes an account with no password, starts the first session from
the product's link, and signs the browser in. From then on the link signs any browser that opens
it into that account. It never expires, but for the one case below. Staff can switch it off and back on.

**The guard: a link only ever opens the account it made.** The email on the page can be changed,
so without the guard anyone could type a shop's email and get into its account. An email that has
any other account is refused, whether typed or filled in, and the page offers the sign-in page.
The account is saved on the link when it is made and can't be set by hand.

- Whoever holds the link is in the shop's account, as with a password. The token is 256 random
  bits, the page is kept out of search engines, and the link never opens an account that was made
  staff or closed since.
- Reading the page's address signs nobody in. Only the page itself does, with a second call
  carrying the CSRF token, so an email scanner that fetches the link has no effect.
- A browser signed in as staff stays staff.
- A typed email is not proven: it may be a stranger's. When that email's owner sets a password (by
  an invite or a reset link mailed to them), the account is theirs, and the link stops opening it
  and offers the sign-in page. A link used with the email it was sent to is not affected.
- Until then a card for a typed email waits: one already waiting stays so, and one added on the pay
  page joins the account when the password is set, from the email the page asks them to open.
- The page's address is a secret, so screen replay and recording start only after it is gone.
- "Forgot your password?" gives the owner of the email a password for the account, should they
  want one.
- **"Set a password" in the app** ([ticket #2026](https://github.com/Julian-Win-Stack/adforge/issues/2026)),
  only while the account has none. On the email the link was sent to, the shop types it there and
  the link goes on working. With a typed email nothing is saved in the app: a link to choose the
  password is mailed to that address, and the window first says that the shop's own link then stops
  opening the account. So it is too once staff switch the link off, so whoever came in with it
  can't keep the account for good. A password signs the account's other browsers out.
- Signed in to the account, a card added on the pay page is the account's at once, as with the
  button in the app. The
  account's card and one waiting for its email count as one shop's: it never gets a second.

## What we turned down

- **A sign-in link emailed on each new device**, and **a separate sign-in for a second person at
  the shop**: more steps, for people who share the shop anyway.
- **A link that expires**: old emails would stop working.
- **A cap on new shops per day**: links go only to shops that replied, and each account has the
  normal free ad limit.

## What would change our mind

A shop's account opened by someone it didn't share the link with, or accounts holding something
worth more than ads, such as a saved card that can be spent from the app.

The first happened on Dec 28, 2026: a link was emailed to two other shops.
[ADR 0067](0067-a-link-sent-to-the-wrong-shop-is-told-and-locks-on-a-press.md) adds a warning and a
lock staff can put on such a link.

## What it changes in the app

`backend/outreach/shop_links.py` and `api.py`, `frontend/src/StartPage.tsx`, and the first steps of
a shop's row on Activity (`backend/activity/timeline.py:SHOP_LINK_STEPS`).
