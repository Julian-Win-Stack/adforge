/** Screen replay through PostHog (spec #1766, ticket #1772): a recording of a shop's screen
 * during a visit, watched on PostHog's site from the visit's row on the Activity timeline.
 *
 * Runs only when the server gives the account a `replay` object (a recorded shop, on a machine
 * with a PostHog key), never for staff nor on a shared video's page. PostHog's library is
 * imported here on demand, so the page loads none of it otherwise. Its calls go to `/relay`
 * on the app's own address (deploy/Caddyfile passes them on). Every text box is masked
 * before anything leaves the browser. Any failure is swallowed: the app and its own
 * recording go on without replay. */

import type { Account } from "./api";
import { setReplay } from "./pageSeen";

/** PostHog's library takes one `init` a page load; a later start (after signing out and in
 * again) identifies the person and starts the recording again. */
let initialized = false;

/** Starts screen replay for `account` when the server says to. Returns a way to stop it, on
 * signing out, so whoever signs in next in the same tab is not recorded as this account. */
export function startReplay(account: Account): () => void {
  const replay = account.replay;
  if (!replay || account.is_staff) return () => undefined;
  let stopped = false;
  let stop = () => {
    stopped = true;
  };
  void (async () => {
    const { default: posthog } = await import("posthog-js");
    if (stopped) return;
    const tell = () => {
      try {
        setReplay(posthog.get_session_replay_url() || null);
      } catch {
        // Replay never breaks the app.
      }
    };
    if (initialized) {
      posthog.identify(replay.id, { email: account.email });
      posthog.startSessionRecording();
      tell();
    } else {
      posthog.init(replay.key, {
        api_host: replay.host,
        ui_host: replay.ui,
        person_profiles: "identified_only",
        disable_session_recording: false,
        session_recording: { maskAllInputs: true },
        loaded: (instance) => {
          instance.identify(replay.id, { email: account.email });
          tell();
          // A new PostHog session (after a long idle) has its own replay address.
          instance.onSessionId(tell);
        },
      });
      initialized = true;
    }
    stop = () => {
      stopped = true;
      setReplay(null);
      posthog.stopSessionRecording();
      posthog.reset();
    };
  })().catch(() => {
    // Replay never breaks the app.
  });
  return () => {
    try {
      stop();
    } catch {
      // Replay never breaks the app.
    }
  };
}

/** Forgets that PostHog was started this page load, for tests. */
export function forgetReplayForTests() {
  initialized = false;
}
