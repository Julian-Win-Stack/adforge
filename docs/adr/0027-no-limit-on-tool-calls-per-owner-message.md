# No limit on the Producer's tool calls per owner message

Decided by Julian on Dec 7, 2026. This replaces the tool-call cap named in
[ADR 0001](0001-agent-loop-with-safety-in-the-tools.md). [Spec #1372](https://github.com/Julian-Win-Stack/adforge/issues/1372)

The app used to refuse the 101st tool call after one message from the shop owner, tell the
Producer to say it had hit "the limit of work for one message", and stop it if it asked for
another tool. The chat then showed "I had to stop for a moment. Send me any message and I'll
pick it up." and nothing more was made until the owner wrote again.

The limit was sized when a chat made one ad. On the live app from Dec 2 to Dec 7 2026, chats
making three ads used 52 to 92 tool calls on one owner message. The limit stopped no chat
after Dec 1, so it caught no loop, and it was one retry round away from stopping a normal
three-ad chat. An owner who gave the go and left would come back to unfinished ads.

The Producer now works on an owner's message until the work is done, however many tool calls
that takes. Its instructions no longer give it a number of tool calls.

## Consequences

- A Producer that loops is no longer stopped by a count of its calls. Julian accepted this risk.
- Some paid work is still bounded by the tools: four clip tries per scene
  (`backend/agents/one_agent_scenes.py:CLIP_LIMIT_REACHED`), the try limit on an asked change
  (`ASKED_CHANGE_TRY_LIMIT`), at most two nudges per owner message (`PRODUCER_MOST_NUDGES`), a
  tool asked to redo finished work handing back what exists, and the retry limits on outside
  services.
- Not bounded by any count: remaking a person's look (`remake_person` with `remake="look"`),
  pictures made for an ad (`MakePicture.run`), and the number of Producer turns
  (`backend/agents/loop.py:_turns`). A Producer that loops on these keeps spending; Julian
  accepted this risk.
- The "I had to stop for a moment" notice stays for the other stops: an unusable model answer
  and an outside service that stays down.
