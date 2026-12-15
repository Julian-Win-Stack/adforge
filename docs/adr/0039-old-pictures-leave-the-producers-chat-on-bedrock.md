# Old pictures leave the Producer's chat where pictures go inside the request

Approved by Julian on Dec 15, 2026. Amends [ADR 0026](0026-keep-the-producer-conversation-append-only.md).
[Spec #1745](https://github.com/Julian-Win-Stack/adforge/issues/1745)

Claude runs through Amazon Bedrock since Dec 15. Bedrock has no file uploads, so every request
carries every picture of the conversation inside it, and Bedrock refuses a request over about
32 MB (31 MB passed, 32 MB was refused). As JPEG, five finished three-ad chats carried 25 to
52 MB of pictures; a summary still left 22 to 34 MB. Stuck chats were at 76k to 130k tokens:
the 1M-token window was not the limit.

Where pictures go inside the request, the Producer's conversation also shrinks by picture size.
Before a turn, the pictures of the request are weighed as they are sent. When they would pass
`PRODUCER_PICTURES_MOST_MB` (24), the oldest leave until at most `PRODUCER_PICTURES_LEFT_MB`
(12) is left, in one step (`backend/agents/picture_room.py`). Each place a picture left says
so in one line, with how to show it again. The shop's photos (library pages and the owner's
photos) and the pictures the Producer's previous turn was not shown never leave. Every word,
tool call and result stays.

A step is saved (`PictureLeft`, one row per place), so every later request renders the same
conversation until the next step. A picture shown again later is shown at its new place.
The step moves `Session.producer_thinking_left_through` forward, so the thinking written
before it is left out from then on and the request is sent once. The turn after a step writes
Claude's cache again and is not reported as an unexpected miss. Summaries are made from the
same conversation with the same pictures gone.

Where pictures go by uploaded file (the Anthropic API), nothing leaves.
