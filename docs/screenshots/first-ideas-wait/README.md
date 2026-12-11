# The first ideas wait: live steps (#1569)

The app at 1280 and 360 px wide, the ideas-wait endpoint faked with the shapes of spec #1567.
Compare with the approved still `docs/design/first-ideas-wait/steps-at-0m46.png`.

- `1-opening-*`: only "Opening your page" works; the site shows.
- `2-reading-1280`: page open (name and site); reading and photo picking work.
- `3-photos-*`: facts as chips; "Picked 5 of 14"; two photos noted (tick), three still sweeping.
- `4-writing-*`: everything found; "Writing three ideas" works.

The Ideas card writing itself in (#1571), taken on one whole wait played on the real backend
of spec #1567 (all four tickets in; outside services and the model faked, the card call handed
over in parts as Claude streams it) with the real page through Vite. Compare with
`docs/design/first-ideas-wait/card-writing-at-1m40.png`.

- `5-card-idea-1-*`: idea 1 cut mid-shot (open shot list, Ember dot), ideas 2 and 3 as grey rows.
- `6-card-idea-3-*`: ideas 1 and 2 finished (facts and "Sells:" lines), idea 3 being written.
- `7-choosing-pick-*`: all three written, the head says "Choosing my pick".
- `8-finished-card-*`: the finished card in its place, shot lists closed, controls in.
