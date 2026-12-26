import { useEffect, useRef, useState } from "react";
import {
  ApiError,
  readFounderVideo,
  removeFounderVideo,
  sendFounderVideo,
  type FounderVideo,
  type FounderVideoState,
  type WatchedRow,
} from "./api";

const COLUMNS: { name: Exclude<keyof WatchedRow, "place">; label: string }[] = [
  { name: "saw", label: "Saw the box" },
  { name: "silent", label: "Played with no sound, 3 s or more" },
  { name: "sound", label: "Tapped for sound" },
  { name: "half", label: "Heard half or more" },
  { name: "end", label: "Heard to the end" },
  { name: "card", label: "Saved a card" },
];
/** How often it asks whether the copy is made: that takes a minute or two. */
const ASK_AGAIN_MS = 4000;

/** Staff's own video beside the note (ticket #2116): choose, replace or remove it, live at once,
 * and how many people watched it from each place. `onSaved` hands the saved one to the previews. */
export function FounderVideoField({ onSaved }: { onSaved: (video: FounderVideo | null) => void }) {
  const [state, setState] = useState<FounderVideoState | null>(null);
  const [sent, setSent] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const making = state?.making ?? false;

  // The previews keep the same object while the same video is saved, so it doesn't start again.
  const saved = state?.saved ?? null;
  const shown = useRef<FounderVideo | null>(null);
  useEffect(() => {
    if (shown.current?.id === saved?.id) return;
    shown.current = saved;
    onSaved(saved);
  }, [saved, onSaved]);

  useEffect(() => {
    let stale = false;
    const ask = () =>
      readFounderVideo()
        .then((found) => {
          if (!stale) setState(found);
        })
        .catch(() => {
          if (!stale && !making) setProblem("Couldn't load your video. Reload the page.");
        });
    if (!making) {
      void ask();
      return () => {
        stale = true;
      };
    }
    const asking = setInterval(() => void ask(), ASK_AGAIN_MS);
    return () => {
      stale = true;
      clearInterval(asking);
    };
  }, [making]);

  async function change(work: () => Promise<FounderVideoState>) {
    setBusy(true);
    setProblem(null);
    try {
      setState(await work());
    } catch (e) {
      setProblem(e instanceof ApiError ? e.message : "That didn't go through. Try again.");
    } finally {
      setBusy(false);
      setSent(null);
    }
  }

  const said =
    sent !== null
      ? `Sending your video: ${Math.floor(sent * 100)}%`
      : making
        ? "Making your video ready. This takes a minute or two."
        : null;
  return (
    <>
      <p className="offer-form-hint">
        It plays beside your note with no sound, and a tap opens it large with sound. Add your
        captions before you choose it. A change here is live without Save.
      </p>
      <div className="founder-video-row">
        <input
          ref={file}
          type="file"
          accept="video/mp4,video/quicktime,.mp4,.mov"
          aria-label="Your video"
          hidden
          onChange={(event) => {
            const chosen = event.target.files?.[0];
            event.target.value = "";
            if (!chosen) return;
            setSent(0);
            void change(() => sendFounderVideo(chosen, (part, whole) => setSent(part / whole)));
          }}
        />
        <button
          type="button"
          className="text-button"
          disabled={busy || state === null}
          onClick={() => file.current?.click()}
        >
          {saved ? "Replace the video" : "Choose a video"}
        </button>
        {(saved || making || state?.problem) && (
          <button
            type="button"
            className="text-button"
            disabled={busy}
            onClick={() => void change(removeFounderVideo)}
          >
            Remove it
          </button>
        )}
        {said && (
          <span className="offer-form-hint" role="status">
            {said}
          </span>
        )}
      </div>
      {(problem || state?.problem) && (
        <p role="alert" className="offer-page-problem">
          {problem ?? state?.problem}
        </p>
      )}
      {state && state.watched.length > 0 && <Watched rows={state.watched} />}
    </>
  );
}

function Watched({ rows }: { rows: WatchedRow[] }) {
  return (
    <>
      <div className="founder-video-scroll">
        <table className="founder-video-numbers">
          <thead>
            <tr>
              <th scope="col">People</th>
              {COLUMNS.map(({ name, label }) => (
                <th key={name} scope="col">
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.place}>
                <th scope="row">{row.place}</th>
                {COLUMNS.map(({ name }) => (
                  <td key={name}>{row[name]}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="offer-form-hint">
        Each person counts once per place, and once in the total. Your own looks are left out. A new
        video starts these numbers again.
      </p>
    </>
  );
}
