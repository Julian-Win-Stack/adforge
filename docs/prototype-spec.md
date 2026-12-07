# Prototype spec

## 1. Shots get room to be felt

- What: The shot-length box on the Ideas card and the two playbook tips no longer say a lift, look or reaction takes two to three seconds. They say a shot plays for its action at real speed plus the time a viewer needs to take the moment in and feel it, that the shot the ad is built on gets the most room, and that every added shot leaves the others less time. The fact that the video model fills empty time with slow motion or a held frame stays.
- Why: After the two-to-three-seconds wording shipped, story ads went from 3 shots of 4.4 to 5 seconds to 4 or 5 shots of 2.5 to 3.2 seconds, and the owner said the clips are cut too fast to feel anything. The Producer wrote exactly 3.0 seconds on 12 of 13 shots in one chat.
- Where: `backend/agents/plan_card.py` (`Shot.seconds`, `shots`), `docs/playbooks/planning.md`, `docs/playbooks/people.md`.
- Shown by ads: not yet. No ad has been made with this wording.
- Done when: the owner has watched ads made from this branch and says the shots have room.
