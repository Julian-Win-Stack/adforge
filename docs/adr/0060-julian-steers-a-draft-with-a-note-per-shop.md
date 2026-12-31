# Julian steers a draft with a note per shop, and his rules beat his sent emails

Approved by Julian on Dec 23, 2026. [Spec #2052](https://github.com/Julian-Win-Stack/adforge/issues/2052). Changes two points of [ADR 0057](0057-an-email-to-a-shop-waits-as-a-draft-and-code-puts-its-links-in.md): the last 10 emails, and what the writer sees.

## What we saw

Julian still typed many shop emails by hand. When he changed his rules, new drafts kept sounding like
the old ones: the writer got his last 10 emails to other shops, of any kind, and nothing said the rules
count more. Drafts already waiting didn't change at all. Late meant 3 days, fixed in code, while he
had asked for 24 hours. And there was no way to tell AdForge something about one shop.

## What we decided

- **A note per shop.** On a draft's row he types what to change or what to know. The email is changed
  within seconds, his own words in it kept. The note stays with the shop: an instruction for this
  email, only background for later ones.
- **One order of weight**: the notes, then the rules of this kind, then the thread, then his sent
  emails. A web address he typed in a note may stand in the email, and with a note the links the
  rules ask for may be left out. A video email always has its video link.
- **His sent emails show only his voice**: the same kind, sent after that box last changed, 10 at
  most. Right after a change there are none.
- **The writer gets the whole thread**, each email with its day and time.
- **Save reaches the waiting drafts** of the changed kinds. One he edited himself is never written
  over: its row says it is from before the change, and it can still be sent. Since Dec 30, 2026 that
  also holds for one he edits while it waits to be written again: his words win.
- **Late is his number of hours**, on "How I write to shops", 24 to start.
- **An email he asks for**, from the shop's panel on Activity, for a shop with nothing waiting. It
  has its own box of rules.

## What we turned down

- **A chat with the writer**: one box and the new draft do the same with less to read.
- **A note that becomes a rule by itself**: "Use for every shop" puts it in the box, and he saves it.
- **Writing over his edited drafts after a Save**, or refusing to send them.
- **Keeping the old emails as examples with a line that rules win**: the examples were the pull.

## What would change our mind

Of his next 20 shop emails, as many typed by hand as before. Notes that say the same for many shops
mean a rule is missing.

## What it changes in the app

`backend/outreach/notes.py`, `draft_writing.py`, `drafts.py`, `silence.py`, `writing.py` and
`to_send_api.py`, the To send page, "How I write to shops", and the shop's panel on Activity.
