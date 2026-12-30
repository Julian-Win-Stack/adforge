# Tell the clothes ad longer shots and keep the app's floor at 1 second

Decided by Julian on Dec 30, 2026. [Spec #2160](https://github.com/Julian-Win-Stack/adforge/issues/2160),
section "Change, Dec 30 2026". Amends
[ADR 0068](0068-tell-the-beats-and-let-the-producer-pick-every-cut.md).

## What we saw

Julian watched 33 clothes ads and found some scenes cut so short that the ad felt rushed. 43 of their
263 shots played about 1 second, and 27 of the 33 ads had one. Every cut was on a beat. The Producer
cut short because we told it to: a close shot for about 1 second, or 2 beats of a fast track.

## What we decided

- **The Producer is told longer shots, in seconds.** 6 or 7 shots, not about 8. A look plays 2 to 3
  seconds, a close shot or a proof 1.5 to 2, and no shot under 1.5. The owner's words still decide.
- **The app's shortest window for this ad stays 1 second.** The told number and the floor are two
  values (`backend/jobs/clothes_ad.py:SHORTEST_SHOT_TOLD`,
  `backend/jobs/assembly.py:minimum_film_seconds`).
- **An idea saved before this keeps the words its chat was given**, from the go to the cuts
  ([ADR 0026](0026-keep-the-producer-conversation-append-only.md)). A new idea is marked when it is
  saved (`backend/jobs/clothes_ad.py:LONGER_SHOTS`), so the new words start with a chat's next Ideas
  card and no finished ad is told to cut again.

## What we turned down

- **A floor of 1.5 seconds.** Beats are measured, so a cut on a beat is often 1.44 to 1.48 seconds
  long. The app would widen it off its beat, and no code moves a cut (ADR 0068).
- **A check or a refusal for a short shot.** The Producer did what it was told, so we changed what it
  is told.

## What would change our mind

New ads that still play shots of about 1 second after the Producer was told, or shops finding the ads
slow.
