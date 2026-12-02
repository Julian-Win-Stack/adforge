# Read one product link before the Producer's first turn

In two live chats, the first answer came after nearly two minutes. The Producer spent a
turn choosing to read the link, then waited for all the page and photo work and wrote
the entire Ideas card before the owner could answer anything.

A chat without a product can start reading one link directly from the owner's message.
The app saves an ordinary `read_page` checkpoint in the Producer's conversation so its
first model turn sees the complete message and the result of the read. The same worker
resumes an interrupted read through that checkpoint. When the owner sends several links,
the Producer decides how to compare them.

Once the full page is available and passes its check, a separate text-only model writes a
short first reply in the Producer's name. This gives the owner questions they can answer
without waiting for the screenshot, the photos or the Ideas card. Both models get the same
question rules. A checkpoint reserves the one attempt for the chat. After an interruption,
the worker can post a saved reply. When an attempt fails or has no saved reply, the Ideas
card carries the questions.

The live measurement is the time from the owner's first message to the first reply and
to the Ideas card. Revisit this split if the reply adds a wait to the card or the owner
still waits too long for the first questions.

See [#981](https://github.com/Julian-Win-Stack/adforge/issues/981).
