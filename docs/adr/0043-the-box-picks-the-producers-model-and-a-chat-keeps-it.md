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

The first GPT Producer response fixes the chat's reasoning effort and image context
compression, even if the service stopped the answer. Later turns and retries send back
the values the service reported, whichever service answers them. The chat leaves a setting
to the service when the first response omitted it. [Ticket #1822](https://github.com/Julian-Win-Stack/adforge/issues/1822)

`GPT_PRODUCER_CACHE_MARKS=1` adds an explicit mark to the end of each GPT Producer request
and to the previous request's end when it still appears exactly once. It keeps automatic
caching on and keeps content blocks in the same form as the marks move. The switch defaults
to `0`. The measured Astra turns already read 99% from the cache on ordinary turns, so a
real-chat comparison must match or improve those reads before a box enables the marks.
[Prompt caching guide](https://developers.openai.com/api/docs/guides/prompt-caching)

## When Azure fails

Julian approved an outage backup on Dec 17, 2026: “ok. i approve. but only if azure is down. and i want it to email to me”. After an initial attempt and retries after 5 and 20 seconds for connection errors, server errors, or retryable rate limits, a GPT Producer asks the same model on OpenAI's own API once. If it answers, the chat stays there while a scene step runs or a page video is being watched. Staff receive one email for the move. The next turn after that work ends tries Azure again. The outage backup requires `OPENAI_API_KEY` and can be disabled with `OPENAI_FALLBACK_TO_DIRECT=0`.

Julian chose a separate rule for Azure's refusal of an input picture: “Split: mine remove, shops go OpenAI”. His own test chats, including machine and ownerless chats, stay on Azure and retry with the refused picture left out. A shop's chat moves to OpenAI's own API for the rest of the chat once that API answers. Julian wants his frequent test runs to spend Azure credits, while moving a shop's chat can cost $1 to $3 in cash and keeps its picture visible. Such refusals send no email (“this is too small thing to email me”). [Ticket #1821](https://github.com/Julian-Win-Stack/adforge/issues/1821)

## Staff chats on Amazon Bedrock

Julian decided on Dec 26, 2026: “every account , except from the staff account which is mine should use azure and my account on main deploy and prototype deploy should use aws”. With `OPENAI_BEDROCK_API_KEY` set, a new Astra Producer chat owned by a staff account runs on Amazon Bedrock. Staff includes the machine account and chats with no owner. Only the Producer and its summaries move; the checks on gpt-6.2-sol stay on Azure and pictures stay on OpenAI.

- A chat stays on the service it started on, because one service can't read reasoning or summaries another one sealed. Ownership is checked on every call, so a chat that passes to a shop moves to Azure.
- Emptying the setting moves every chat back to Azure from its next turn. A saved summary is rebuilt there once. A chat that left Bedrock doesn't return.
- An outage on Bedrock is retried there and never moves the chat by itself.
- Bedrock's global profile costs OpenAI's own price. It caches prompts without marks, as Azure does. It refuses the image compression setting, so that setting isn't sent.
