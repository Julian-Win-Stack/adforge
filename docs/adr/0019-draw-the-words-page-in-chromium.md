# Draw the words page in Chromium

Part of the flexible agent rebuild in [#810](https://github.com/Julian-Win-Stack/adforge/issues/810) and [#873](https://github.com/Julian-Win-Stack/adforge/issues/873).

A words page can place text and graphics on the ad's timeline, including across cuts. The
drawing step opens its HTML and inline CSS in headless Chromium. It sets the time of each
frame, including CSS animations and entry transitions, and saves a transparent PNG video.
FFmpeg can lay this video over the footage without losing the alpha channel. The same clock
can draw a single PNG for preview without encoding a video.

Chromium supplies browser text layout, fonts and CSS animation. The renderer pauses and
seeks animations because using wall time would make the picture depend on how long a
frame took to draw. The alternative of drawing each element with FFmpeg would require
rebuilding browser layout and animation rules.

The browser has no network connection. The renderer checks HTML and CSS references
against the named assets, and only those bytes and shipped fonts can be served to the
page. The renderer refuses scripts and embedded pages, and the browser also blocks
scripts by policy. Drawing runs inside one worker step with a deadline and a shared
disk limit for temporary frames and output. Both are cleaned up when a draw fails.

Chromium runs under its own Linux sandbox as a dedicated non-root user in both images.
The worker's [seccomp profile](../../backend/chromium-seccomp.json) comes from
[Moby's default profile](https://github.com/moby/profiles/blob/a0fa70805f742f7da15b367770d802ea2a86c68b/seccomp/default.json),
with the three namespace syscalls needed by Chromium allowed. Run Compose from the repo
root, with unprivileged user namespaces enabled on the Docker host. The worker keeps its
existing user and access to stored media. There is no unsandboxed browser fallback.

The timing attributes, named asset URLs and animation contract are documented in
[`jobs.words_page`](../../backend/jobs/words_page.py). This step has no caller until
[#874](https://github.com/Julian-Win-Stack/adforge/issues/874).
