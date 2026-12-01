# Show requested media directly to the Producer

Approved in [the agent rebuild spec](https://github.com/Julian-Win-Stack/adforge/issues/810) and [#823](https://github.com/Julian-Win-Stack/adforge/issues/823).
Supersedes the sub-call decision in [0010](0010-one-agent-after-the-first-clip.md)
and updates the picture budget in [0018](0018-show-the-producer-the-product-library.md).

An owner can point to a picture or a moment in a clip while discussing an ad. A sub-call returned
a summary without the whole conversation, so the Producer had to decide what to do from its
secondhand account.

The Producer calls `see` to bring a clip's time-labelled frames, a scene version, a fix try,
a numbered starting or end picture from a scene card, the presenter, a place, a whole library
picture or the library sheets into its own conversation.
Clip and try answers include their references, prompt and check findings when available. Code
assembles these answers from the saved media. The Producer decides what it sees in the owner's
context.

The model takes at most 50 images. A new page or library view has up to 25 sheets. Larger libraries
give the number to request next. A direct media answer fits its frames side by side into up to
25 pictures. The latest answer of each kind stays in view. Up to 30 older pictures fill remaining
space, newest first. When an older answer loses its pictures, the answer says how to show them
again. A stored library answer from before the split may lose some sheets to make room for a direct
media answer.
