# Keep the Producer's conversation append-only between summaries

Approved by Julian on Dec 6, 2026. This updates the conversation handling in
[ADR 0025](0025-run-the-producer-on-claude-opus.md). [Spec #1321](https://github.com/Julian-Win-Stack/adforge/issues/1321)

A three-ad chat took 23 Producer turns and cost $21.48. Once pictures arrived, 14 of
15 turns read zero cached tokens. The app was moving and hiding pictures and dropping older
thinking blocks when the owner wrote, so Claude kept paying to store the conversation again.

The prototype cost $10.54 over 57 turns, including work after delivery. The 55 turns that
followed the preceding turn within five minutes read the previous cached prefix. It carried
up to 161 pictures, with a maximum request size of 0.59 MB using file IDs. Inline image data
would have hit the request size limit at about 99 pictures. A $0.18 summary
after delivery reduced the next turn's input from 602,275 tokens to 126,639. The owner came
back after the cache expired, and that turn cost $0.41.

The Producer keeps what it has already sent in order. Each picture stays with the first
answer that showed it. Anthropic files are keyed by the picture in the file store, so later
requests reuse the file ID. The Producer sends its earlier tool calls with their thinking.
Nothing follows the conversation: the status note that did is gone (see the amendment below).
Cache marks
cover the instructions, the previous request's end when it is still in view, and the current
conversation's end. Each turn records fresh, read and written tokens and reports unexpected
misses when a turn starts less than 270 seconds after the previous one and reads less than
90% of the previous turn's cached input. A summary saved in between starts a new prefix.
If Anthropic rejects a stored file ID, the retry replaces the rejected ID. If Anthropic
rejects replayed thinking, the retry omits it for that request and records a notice. A summary
request does the same: refused thinking is left out of a second summary request, with the same
notice, so a refusal can't stop a chat from shrinking.

A deploy that changes the Producer's instructions or tool wording makes Claude refuse the
thinking a chat wrote before it. When a Producer turn is retried for that, the chat remembers
the last tool call of the refused request (`Session.producer_thinking_left_through`): every
later turn and summary request leaves out the thinking of that call and earlier ones and keeps
the thinking written after it. The retried turn was taken with none of that thinking, so each
later request still starts word for word with what Claude saw before. A later refusal (a second
deploy) moves the mark forward; a summary's own retry doesn't move it. Measured Dec 9, 2026
before this: a chat that saw one deploy was refused on all 53 turns until its next summary,
each sent twice and without any thinking.

Claude's signed summary is the only way the conversation shrinks. After delivery, a check
runs after 240 seconds of inactivity and considers conversations of at least 200,000 input
tokens. Before a turn, the safety trigger checks for at least 800,000 input tokens on the
last successful turn or more than 500 pictures in the request being prepared. These triggers
keep the latest three or twelve assistant messages, respectively. A summary in progress after
delivery is discarded if the shop owner writes. A safety summary that failed, was discarded
or was left unfinished is asked for again at the next turn start, once per turn start. A saved summary carries a new note with the
shop's photos and any tip pages the current step needs, placed after the kept turns. The
same note gives, once, the ads as they stood when the summary was saved: each ad's state,
the Producer's notes for later and the reference-video
breakdowns whose calls were summarized away, and the chat pictures with their numbers. It is
saved once and never rebuilt.

The summary prompt asks Claude to quote every owner instruction verbatim. Four prototype
summaries kept all 15 requests from the test conversation. This decision covers the
Producer's conversation only. Its scope leaves out a separate record of old owner messages,
smaller images, an hour-long cache, keep-alive requests, repeating full tip pages on every
turn, changes to the status note or thinking mismatch count, remote file deletion, changes
to how the Producer makes ads, and deployment. Existing conversations keep any historical
fold or hidden-picture records. The Producer keeps the first rendering of each historical
folded answer, including any restored advice, on later turns. The first production turns
should show warm cache reads in the model call records. If sustained misses return or
summaries lose owner instructions, those records identify the turns to investigate.

## Amended Dec 8, 2026: no status note

Decided by Julian on Dec 8, 2026 ("i think we should remove the note", "this is useless
imo"). [Spec #1419](https://github.com/Julian-Win-Stack/adforge/issues/1419), built by #1426.

Until then a status note, built from the database before every Producer call, was sent after
the conversation. It repeated what the conversation already held, and its `NOW:` tips were
fixed lines. Claude accepts a replayed thinking block only when everything before it in the
request is word for word what it was when the block was written; the note sat at the end of
each request and was gone from that place on the next, so every turn broke that. Measured on
Dec 6 to 8, 2026: on a test chat the count of mismatched thinking blocks grew by exactly one
per step; the Claude account in use since Dec 7 answers a mismatch with a refusal, so turns
were taken again without the Producer's earlier thinking (571 times by Dec 8), and every
summary failed (153 of 153) until it got its own retry; and the note's 6,000 to 10,000 fresh
tokens a step cost $2.15 of the Producer's $10.54 on the test chat.

Now a Producer request holds the instructions, the tools and the conversation, and nothing
after it. Every fact the note alone carried reaches the conversation once, where it changes:
each scene's state in the answer or step note that changed it and in `read_ad`; the facts
that change with no tool call as system notes, told again when they change or after a
summary cut them away; each picture's chat picture number where it arrives; and after a
summary, the ads' state once in the saved note. Left out on purpose: the `NOW:` reminder
lines (the full tip page still arrives at its step and after a summary), the repeated notes
for later, the repeated reference-video breakdown and the per-turn scene list. A chat picture
whose number no text in the conversation gives is named once with it. A chat begun while the
note was sent is told once, on its first turn without it, each ad's scene state and the notes
on calls an old fold shows as one line. Its earlier thinking was
written with a note after it, so Claude refuses it once more and the existing retry carries
the turn on without it. A turn recorded with a note still loads.

## Amended Dec 9, 2026: a request always ends on the app's or owner's side

[Ticket #1473](https://github.com/Julian-Win-Stack/adforge/issues/1473), under spec #1419.
Claude refuses a request whose last message is the Producer's own ("must end with a user
message"). Without the status note, a request ended on whatever the conversation ended on.
When the owner tapped their Ideas card picks, the app's "Ad N: I'll make…" lines came last,
posted as the Producer's own, and the turn failed.

Before a Producer turn, when the conversation as it will be sent (summaries included) ends on
the Producer's side and a turn will be taken, the app saves one passive system note at the
end, "Carry on from what is above." (`backend/agents/loop.py:_end_on_the_apps_side`). It is
saved once and keeps its place on every later request, like any other note; nothing is added
unsaved in the adapter, which would change what Claude saw before. The fake Claude in the
tests refuses a request that does not end with a user message, for turns and summaries.


## Amended Dec 17, 2026 for GPT Producer chats

[Spec #1817](https://github.com/Julian-Win-Stack/adforge/issues/1817) and
[ticket #1823](https://github.com/Julian-Win-Stack/adforge/issues/1823) apply the same
delivery and safety triggers to GPT chats. OpenAI's built-in compaction takes the
conversation prefix through the last complete older turn. Keeping the shop owner's
words is best effort, as Julian approved. The app replays every item returned by
compaction in order, then the kept turns and the saved note with the current work
and the shop's photos.

Azure OpenAI and OpenAI's own API each need a sealed block from their own service.
If a service refuses the other service's block, the app compacts the saved prefix
again on the refusing service, saves its block beside the first, and retries the
turn there. Later turns use the block for their own service. The app records each
compaction call and its cost against the summary.

Visible pictures retained by compaction count toward the Producer's request limit.
When a rebuilt prefix retains more pictures, the usual picture-room step makes
space before the turn is retried on that service.
