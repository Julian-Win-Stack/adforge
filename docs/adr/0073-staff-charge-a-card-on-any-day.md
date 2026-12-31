# Staff charge a card on any day; the 14 days are a promise in words

Approved by Julian on Dec 31, 2026 ("Yes, build all of it").

## What we saw

136 shops had been sent their own link and 9 of them finished an ad. None saved a card. A shop that
pressed Download met a box that said it would be charged on the day AdForge launches, with no date,
and that it could only take its card back by email. And cards could only be charged all at once.

## What we decided

- **Staff charge one shop with one button**, on its row of Free ads and cards, with one ask. The card
  is charged at once, before or after launch. Its paid month, receipt and failure are those of
  Charge the cards. It doesn't count as launch, so every other shop is still offered to add a card.
- **Shops are told nothing is charged for at least 14 days**, and that Julian emails before any
  charge. The box, the emails and the Terms say so.
- **The app doesn't check either.** Julian keeps both by hand: "There is no lock like that. I am gonna
  charge whenever I want." No code counts days, warns, or sends that email.
- **A shop removes its card itself**, from its account menu, until it is charged.

## What we turned down

- **A Charge button that waits 14 days, or for the email.** The app refuses only what it must, and the
  only person who can press it is the one who made the promise.
- **Remove my card in sight all the time.** It sits in the account menu, where the box says it is.

## What would change our mind

More than one person charging cards, or a shop charged earlier than it was told.

## What it changes in the app

`backend/accounts/founding_offer.py` (`charge_shop`, `charge_waiting_card`, `remove_my_card`),
`People.tsx`, `RemoveMyCard.tsx`, and `manage.py say_fourteen_days` for the words saved on a machine.
