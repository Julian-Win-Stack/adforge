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
The status note is built from current state and follows the cached conversation. Cache marks
cover the instructions, the previous request's end when it is still in view, and the current
conversation's end. Each turn records fresh, read and written tokens and reports unexpected
misses when a turn starts less than 270 seconds after the previous one and reads less than
90% of the previous turn's cached input. A summary saved in between starts a new prefix.
If Anthropic rejects a stored file ID, the retry replaces the rejected ID. If Anthropic
rejects replayed thinking, the retry omits it for that request and records a notice. A summary
request does the same: refused thinking is left out of a second summary request, with the same
notice, so a refusal can't stop a chat from shrinking.

Claude's signed summary is the only way the conversation shrinks. After delivery, a check
runs after 240 seconds of inactivity and considers conversations of at least 200,000 input
tokens. Before a turn, the safety trigger checks for at least 800,000 input tokens on the
last successful turn or more than 500 pictures in the request being prepared. These triggers
keep the latest three or twelve assistant messages, respectively. A summary in progress after
delivery is discarded if the shop owner writes. A safety summary that failed, was discarded
or was left unfinished is asked for again at the next turn start, once per turn start. A saved summary carries a new note with the
shop's photos and any tip pages the current step needs, placed after the kept turns. The
same note gives, once, the ads as they stood when the summary was saved: each ad's state
without the `NOW:` reminders, the Producer's notes for later and the reference-video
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
