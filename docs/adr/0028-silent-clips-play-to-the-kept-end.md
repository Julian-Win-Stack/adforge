# Silent clips play to the end the Producer kept

Decided by Julian on Dec 9, 2026. [Spec #1472](https://github.com/Julian-Win-Stack/adforge/issues/1472)

A silent shot is planned at some seconds, filmed as a clip a little longer (the video model
makes whole seconds, `backend/jobs/pace.py:h3_planned_clip_seconds`), and the action is
written to fill the whole clip. The Producer then keeps the clip and says where its action
is over. The join used to play the clip from its start for the planned seconds only, and the
beat fit could shorten it again to land on a beat. So the end of the action, the part the
shot was written for, was thrown away: on three ads the owner called rushed, clips of 4 to
5.2 s played about 3.1 s each.

The ad now cuts where the Producer asks. A music-only clip plays, in order of what exists:
its cut window, its clean stretch (clean seconds or the action cut saved at the keep step),
or the whole clip. The planned seconds no longer cap it, and the music never moves the cut,
earlier or later (`backend/jobs/work.py:ad_timeline`).

## Consequences

- An ad runs longer than its plan's seconds add up to, about a second per silent shot.
  Julian accepted this, also when the owner picked a length. The plan's length checks still
  add up planned seconds.
- Silent cuts no longer land on music beats. The Producer can still choose a window by hand
  to land one. The cut-to-beat fitting (`beats.on_the_beat`) was removed; new finished ads
  store an empty `music_beat_cuts`, and older ads keep theirs; the next join of an older
  ad uses the new rule. Finding beats in a track (`beats.find_beats`) and the
  `beats_not_found` notice kind stay: the first for choosing where the music starts so its
  beats meet the cuts, if Julian wants that later, the second so older notices still read.
- New music is asked long enough for each silent shot at its filmed length
  (`backend/jobs/work.py:music_seconds`), since that is what plays.
- Shortening a kept shot is done with `set_cut_windows`. A replan that only lowers a kept
  scene's seconds makes it a new scene, and its answer says so.

## Turned down

- Trimming the ad back to the planned or owner-picked length: it would cut actions again.
- Counting each shot at its clip's length in the plan: Julian chose to let the longer ad come
  out instead.

What would change this: owners asking for shorter ads, or graded ads where the kept end
drags. Then shorten with cut windows, not by the planned seconds.
