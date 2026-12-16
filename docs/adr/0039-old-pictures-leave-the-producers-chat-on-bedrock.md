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
`PRODUCER_PICTURES_MOST_MB` (26), pictures leave in one step until
`PRODUCER_PICTURES_LEFT_MB` (12) is left (`backend/agents/picture_room.py`), in groups, oldest
first in each: pictures shown once to check a result (clip and ad frames, words-page and
end-card previews, close frames); drawings a newer one of the same scene replaced; other
pictures; a scene's newest drawing once its clip is kept, only down to
`PRODUCER_PICTURES_CURRENT_MB` (18); and a scene's newest drawing while it is still being made,
only while the request is over the upper line. `PRODUCER_PICTURES_LEAVE_ORDER=oldest` lets them
go oldest first instead. The shop's photos (the library pages and owner photos a summary's note
carries) and the pictures the previous turn was not shown stay. A last net weighs the whole
request (words, thinking, tools and pictures): over `PRODUCER_REQUEST_MOST_MB` (30), more leave
in the same order, the new pictures last, and a notice records it. Each place a picture left
says so in one line, as a model fact, with the free call that shows it again: `see` with the
scene-card number for a scene's drawing. Every word, tool call and result stays.

Replayed free over the saved hammock and copper-bracelet chats (Dec 15): with no rule their
requests reached 105 and 102 MB of pictures; with this one at most 26 MB, in 6 steps each,
no scene's current drawing out of view while it was being made, and no picture the Producer
named afterwards out of view. Oldest first took a current drawing out 11 and 17 times.

A step is saved (`PictureLeft`, one row per place), so every later request renders the same
conversation until the next step. A picture shown again later is shown at its new place.
The step moves `Session.producer_thinking_left_through` forward, so the thinking written
before it is left out from then on and the request is sent once. The turn after a step writes
Claude's cache again and is not reported as an unexpected miss. Summaries are made from the
same conversation with the same pictures gone.

Where pictures go by uploaded file (the Anthropic API), nothing leaves.

A picture whose file was deleted (clip snapshots older than 7 days go every night, #1751)
leaves the same way, before any turn and by file too: one `PictureLeft` row per place, its
label kept with the free call that shows it again, which cuts the frames anew. It is recorded
as the developer notice `picture_file_missing`.
