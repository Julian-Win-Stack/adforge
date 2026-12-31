# The app opens another product's chat

Approved by Julian on Dec 30, 2026 ("Yes, all of it"). It replaces the answer to another product's page in spec #247 point 13, the hard list.

## What we saw

A shop opened its own link, which was filled in with one product, and wrote that it wanted another
one instead. The agent told it to start a new chat and paste the link there, then said so again a few
seconds later because the app had pushed it to carry on. The shop left, came back, pasted the other
product's link in the same chat, and was told to start a new chat a third time. It left without an ad.
Its message had also waited over a minute behind the first product's page read.

## What we decided

**A shop never hears "start a new chat". The app opens it.** A chat stays about one product.

- **The app looks at every new link in a shop's message itself**, once the chat has its product, and
  before the Producer's next turn. The Producer reads the shop's words and says when a link belongs in
  this ad (joined, compared or an example). Unless it does, the app opens the product's own chat as
  that turn ends, with the shop's own message as its first message, and moves the shop there.
- **A product only named** is searched for on the shop's site and shown with its photo, its name and
  one button, since a search can find a look-alike. Not found: the agent asks for the link.
- **Before the first Ideas card a shop's message is read at once.** It cuts a Producer turn as Send
  now does, and a page still being read goes on by itself while the message is answered.
- **The old chat stops when nothing was made in it**, as a pause would stop it. One making an ad
  finishes it.
- **A product that already has a chat goes to that chat.** One press, or two on two devices, is one
  chat.
- After a safety-filter stop a new link opens its chat without a Producer turn, which the filter would
  stop again. A full chat's last line has the button.

## What we turned down

- **Swapping the product inside the chat.** The Producer's conversation only grows (ADR 0026), so the
  first product's page would stay in its memory, its background work would still be running, and it
  could only work before the first ad.
- **A button for a pasted link too.** The shop already said which product it wants.
- **Opening the new chat before the Producer reads the words.** A bare link can be the answer to "send
  me the other piece's link", which belongs in the same ad (ADR 0059).
- **Letting the Producer decide whether to look.** Opening must not depend on a model choosing to.

## What would change our mind

Shops that go back to the old chat after being moved, or chats opened for a link that was only an
example.

## What it changes in the app

`backend/agents/other_products.py`, `own_chats.py`, `page_reads.py`, `send_now.py`, `hard_list.py`,
`chat/models.py:OtherProduct`, and `frontend/src/OtherProductCard.tsx`.
