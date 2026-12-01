# Watch product videos on the clip judge's GPT route

Supersedes [0009](0009-videos-watched-whole-by-the-watcher.md).

The watcher gives the planner and the scene agent evidence about product use and moments
they can reuse. The rebuild puts this watch on the app's main vision route while keeping the
watch, its numbered moments, its look frames and its transcript readable by existing callers.
[#820](https://github.com/Julian-Win-Stack/adforge/issues/820)

- **Frames.** FFmpeg samples at five frames per second. The watcher and scene agent share the
  four-frame sheets. Each sheet names its frame times from left to right, preserving a late
  video track's offset. A watch request uses the clip judge's limit of 50 pictures, so a part
  covers up to 40 seconds of pictures.
- **Words and times.** ElevenLabs supplies words with their original video times. Each regular
  part gets the words that start in it, and the watcher returns times relative to that part.
  The app offsets its answers, clamps moments at part boundaries and keeps the watch in the
  original video's seconds. The three-minute video limit and 600-second request timeout stay.
- **Refusals.** The watch is retried after an input refusal. If removing the transcript clears
  the refusal, the images are kept and the refused words are left out. Otherwise the existing
  halving search finds the refused sheets, with up to 16 probes per video. Remaining probes
  can check smaller groups after a group refusal. The watcher reads the ranges it can keep
  and uses their already shown samples for look frames when picture spans are refused. Its
  owner and developer notices report omitted words and omitted picture spans.
- **Admission.** Watch and probe attempts share two slots across workers. That limits the
  watcher's image-heavy bursts on the same deployment the clip judge uses. The gateway's
  ordinary provider routing, retries and timeout handling apply to each part.

The normal page and owner video flows use the new watcher. The old direct Gemini adapter
remains available until [#821](https://github.com/Julian-Win-Stack/adforge/issues/821).
