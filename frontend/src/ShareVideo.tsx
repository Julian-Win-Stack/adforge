import { useState } from "react";
import { shareVideo, stopSharing } from "./api";

/** Where sharing one video stands: not asked yet, asking, the link shown (and whether it
 * was copied), sharing stopped, or the link not made. */
type ShareState =
  | { at: "idle" }
  | { at: "asking" }
  | { at: "shown"; link: string; said: string }
  | { at: "stopped" }
  | { at: "failed" };

/** One video the owner can share (spec #1330): which chat message holds it, and where. */
export type SharedVideoRef = { sessionId: string; message: number; position: number };

export type Share = ReturnType<typeof useShare>;

const IDLE: ShareState = { at: "idle" };
const COPIED_FIRST = "Link copied. Anyone with it can watch and download this video.";
const NOT_COPIED = "Anyone with this link can watch and download this video.";

async function copied(link: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(link);
    return true;
  } catch {
    return false;
  }
}

/** Sharing one video: a press of Share makes its link (or gives back the one that works) and
 * copies it; Copy link copies it again; Stop sharing ends it for good. */
export function useShare(video: SharedVideoRef) {
  const { sessionId, message, position } = video;
  // Kept with the video it is for, so a newer video in the same place starts afresh.
  const of = `${sessionId}:${message}:${position}`;
  const [kept, setKept] = useState<{ of: string; state: ShareState }>({ of, state: IDLE });
  const state = kept.of === of ? kept.state : IDLE;
  const setState = (next: ShareState) => setKept({ of, state: next });

  async function share() {
    if (state.at === "asking") return;
    setState({ at: "asking" });
    let link: string;
    try {
      link = await shareVideo(sessionId, message, position);
    } catch {
      setState({ at: "failed" });
      return;
    }
    setState({ at: "shown", link, said: (await copied(link)) ? COPIED_FIRST : NOT_COPIED });
  }

  async function copy() {
    if (state.at !== "shown") return;
    const said = (await copied(state.link))
      ? "Link copied."
      : "Couldn't copy. Select the link and copy it yourself.";
    setState({ ...state, said });
  }

  async function stop() {
    if (state.at !== "shown") return;
    try {
      await stopSharing(sessionId, message, position);
    } catch {
      setState({ ...state, said: "Couldn't stop sharing. Try again." });
      return;
    }
    setState({ at: "stopped" });
  }

  return { state, share, copy, stop };
}

/** The Share button, beside a video's Download. */
export function ShareButton({ share, label }: { share: Share; label?: string }) {
  return (
    <button
      type="button"
      className="share-button tap-area"
      aria-label={label}
      disabled={share.state.at === "asking"}
      onClick={() => void share.share()}
    >
      Share
    </button>
  );
}

/** Under the row with Share: the link to give out, Copy link and Stop sharing, or what
 * happened. Nothing before the first press. */
export function ShareBox({ share }: { share: Share }) {
  const { state } = share;
  if (state.at === "idle" || state.at === "asking") return null;
  if (state.at === "stopped" || state.at === "failed") {
    return (
      <p className="share-box share-box-said" role="status">
        {state.at === "stopped"
          ? "Sharing stopped. That link no longer works."
          : "Couldn't make the link. Try again."}
      </p>
    );
  }
  return (
    <div className="share-box">
      <p className="share-box-said" role="status">
        {state.said}
      </p>
      <div className="share-link-row">
        <input
          readOnly
          aria-label="Link to share"
          value={state.link}
          onFocus={(event) => event.currentTarget.select()}
        />
        <button type="button" onClick={() => void share.copy()}>
          Copy link
        </button>
        <button type="button" onClick={() => void share.stop()}>
          Stop sharing
        </button>
      </div>
    </div>
  );
}
