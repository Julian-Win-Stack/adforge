# Draw pictures on Azure first, and on OpenAI only for shop owners or after a safety refusal

Decided by Julian on Dec 30, 2026: "for all the user accounts, it's going to be in the order 2.6
on Azure, then 2.5 on Azure, then OpenAI. for the rest, just use 2.6 on Azure, then 2.5 on
Azure". It replaces the part of [ADR 0040](0040-draw-pictures-on-image-2-6-with-azure-on-2-5.md)
that kept Azure as a money fallback on 2.5; Azure now has 2.6.

Why: OpenAI's picture bill is paid in cash, about $0.94 an ad (12 ads, Dec 20). Azure is paid
from credits.

- **The order.** Every picture is tried on `catalog.AZURE_PICTURE_MODELS`: 2.6, then 2.5. A model
  that has no free place right now, is down or is out of credits passes the picture on.
- **A shop owner's account** then draws on OpenAI's own API, so it never waits for Azure's limit.
- **Everyone else** (staff, the machine account, chats with no owner, work with no chat) waits
  for a place on Azure. When both models are down or out of credits it tries again after the
  usual retry waits, then stops with a developer-only `azure_pictures_stopped` notice. It is not
  drawn on OpenAI.
- **A safety refusal**, for every account, goes from 2.6 to 2.5 and then to OpenAI. Julian first
  had staff pictures stop there, then changed it: a refused photo would stop the chat for good.
  Azure takes no per-request `moderation`, so it refuses some photos OpenAI accepts.
- **Any other Azure error**, such as a request one model does not take, also passes the picture on,
  but a staff picture stops there rather than go to OpenAI.
- **OpenAI out of money.** A shop owner's session then waits for Azure as staff do, and OpenAI is
  not asked again in that session (developer notice `pictures_on_azure`).

How it is paced: Azure allows 10 pictures a minute per model. Each machine has
`ADFORGE_AZURE_PICTURES_PER_MINUTE` places per model (8 live, 2 on the test box), each free again
a minute after it was taken, so pictures asked for together are drawn together. Six sent in the
same second were all drawn (Dec 30, real calls). A model that was down or out of credits gets
nothing for 30 seconds, or for as long as Azure said to wait. One that never answered rests 5
minutes, as each picture sent there would wait two minutes to learn that.

With Azure not set up, every picture is drawn on OpenAI, for staff too: a developer's machine
with one key still works.

Microsoft's price page shows no number for 2.6 (Dec 30), so Azure's calls are recorded at
OpenAI's price for the same model.

Turned down: spreading Azure's pictures evenly over the minute, as OpenAI's are. An ad asks for
its pictures together, so most of a shop owner's would find no place and go to OpenAI for cash.

What would change our mind: Azure turning bursts away, its credits running out, or its safety
filter refusing so many shop photos that most pictures are drawn on OpenAI anyway.
