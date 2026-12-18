# The box picks the Producer's model and a chat keeps it

Approved by Julian on Dec 17, 2026. [Spec #1817](https://github.com/Julian-Win-Stack/adforge/issues/1817) · [Ticket #1818](https://github.com/Julian-Win-Stack/adforge/issues/1818) · [Amends ADR 0025](0025-run-the-producer-on-claude-opus.md)

Julian compared 18 one-ad chats across both models and three more ads on each. He judged
that there was little difference in the ads. Producer turns cost about $2.70 per ad on Astra
and $3.20 on Opus. Astra can use Julian's Azure credits and gives the Producer a second
supplier.

The box's `PRODUCER_MODEL` setting accepts `claude-opus-5-5` (the default) or
`gpt-6.3-astra`. The first Producer turn records the chat's model. A chat with earlier
recorded Producer calls keeps the first one's model if it is one of those two choices.
Older chats whose first call used Sol keep using Opus, which succeeded Sol as the Producer
model in December 2026. Their saved Opus summaries remain readable. Scene agents, checks,
and media jobs keep their own catalog choices.

Astra charges $8 per million fresh input tokens, $40 for output, $0.40 for cache reads,
and $10 for cache writes. The app records each kind of token on Producer calls. A GPT turn
starting within 25 minutes of the previous answered turn raises a developer notice if it
reads less than 90% of that turn's cache reads and writes. A saved summary, a step that
removed old pictures, or a change of answering service accounts for a cold cache. Opus
keeps its existing 270-second window. Astra's published context is 1,050,000 tokens, up
to 922,000 of them input. [Astra model card](https://developers.openai.com/api/docs/models/gpt-6.3-astra)
