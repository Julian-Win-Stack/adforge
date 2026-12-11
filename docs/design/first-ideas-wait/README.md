# The first ideas wait: the look the owner approved

Julian approved this look on Dec 10 2026 for the wait between a shop owner's first product link
and their first Ideas card.

- `mock.html`: open it in a browser. It plays the whole wait on one clock, today's look on the
  left and the approved look on the right, with a scrubber and speed buttons. Its styles use the
  app's own tokens from `frontend/src/styles.css`, so sizes, colours and motion can be read
  straight from it.
- `steps-at-0m46.png`: the live steps before the card.
- `card-writing-at-1m40.png`: the card while the agent writes it (right side).

The earrings, shop name and timings in the mock are stand-ins. In the app every line and picture
comes from what the app really has at that moment.

Where the mock and the real Ideas card (`frontend/src/PlanCard.tsx`) differ in what an idea
shows, the real card wins: the mock has a "Feeling" line, the real card has the facts line and
the "Sells" line. The mock is the reference for layout, motion and marks, not for which boxes an
idea has.
