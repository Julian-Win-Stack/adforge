# Run the Producer on Claude Opus 5.5

[ADR 0026](0026-keep-the-producer-conversation-append-only.md) updates the conversation handling in this decision.
[ADR 0043](0043-the-box-picks-the-producers-model-and-a-chat-keeps-it.md) keeps Opus as the default and lets a box start future chats on Astra.

Approved by Julian on Dec 6, 2026. [Spec #1295](https://github.com/Julian-Win-Stack/adforge/issues/1295)

With the same product page, app and first message, GPT 6.2 Sol showed a hand touching the
product or another person in 1 of 4 scenes with people. Astra showed it in 4 of 6 and
Opus in 6 of 9. Only Opus showed the giver handing the gift over and putting it on the
receiver. Julian judged the Opus ads significantly better. In six ads across two product
pages, 50 Opus turns completed without a model refusal or rejected thinking replay.

Every Producer turn uses Claude Opus 5.5 through the Anthropic API. The first reply, page
reading, photo selection and labelling, picture and clip checks, media generation and music
keep their existing models.

The Anthropic client retries connection, rate-limit and server errors when opening a request.
An interrupted or overloaded stream gets up to two new attempts. If those retries run out,
or Claude refuses or returns an unusable answer, the Producer stops and gives the
owner the existing message. The owner's next message resumes the session. The developer
record distinguishes outages, unusable answers and other rejected requests. There is no
fallback model.

A turn replays Claude's thinking with its tool calls and logs how many blocks Anthropic
reports as mismatched. If Claude rejects the replay, the same turn is taken once without
the thinking blocks and the developer gets the existing reasoning-dropped notice.
Conversation trimming and folding stay as they are. Making conversation input append-only
is a separate decision.

Julian pays for the Anthropic API without credits. The six ads cost $41.93 in Producer
turns, about $7 per ad. The earlier GPT 6.2 Sol runs cost about $2–3 per ad. Opus charges
$4 per million uncached input tokens, $20 per million output tokens, $0.20 per million
cache-read tokens and $5 per million five-minute cache-write tokens. The model call
records include all four.
