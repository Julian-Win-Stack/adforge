import { useState, type FormEvent } from "react";
import { useUnsentWork } from "./newVersion";
import {
  ApiError,
  editWaitingMessage,
  removeWaitingMessage,
  sendWaitingMessageNow,
  type Message,
} from "./api";

/** How an owner's message row looks while it waits for the Producer: dimmed, with Send now,
 * Edit and Remove under it once pointed at, focused or tapped; once read, it brightens with a short
 * fade. Returns the row's extra class names and its tap handler. */
export function useWaitingLook(waiting: boolean): { className: string; onClick: () => void } {
  const [wasWaiting, setWasWaiting] = useState(waiting);
  const [tapped, setTapped] = useState(false);
  if (waiting && !wasWaiting) setWasWaiting(true);
  if (!waiting && tapped) setTapped(false);
  const className = waiting
    ? ` message-waiting${tapped ? " message-waiting-open" : ""}`
    : wasWaiting
      ? " message-waiting-read"
      : "";
  return { className, onClick: () => setTapped(waiting) };
}

const SEND_NOW = Symbol("send now");

export function WaitingMessage({
  sessionId,
  seq,
  text,
  editable,
  waiting,
  taken,
  sendable = true,
  sendingNow = false,
  onChange,
  onRefresh,
}: {
  sessionId: string;
  seq: number;
  text: string;
  editable: boolean;
  waiting: boolean;
  taken: boolean;
  /** Whether Send now can be used on it: a pasted page is code's to read. */
  sendable?: boolean;
  /** Send now was used on it: it is being sent now, and can no longer be changed. */
  sendingNow?: boolean;
  onChange: (message: Message | null) => void;
  onRefresh: () => void;
}) {
  const [words, setWords] = useState<string | null>(null);
  // An open edit holds off the reload after a deploy.
  useUnsentWork(words !== null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  /** `edit` is the new words, null to remove it, or SEND_NOW. */
  async function change(edit: string | null | typeof SEND_NOW) {
    setSaving(true);
    setError("");
    try {
      if (edit === SEND_NOW) {
        onChange(await sendWaitingMessageNow(sessionId, seq));
      } else if (edit === null) {
        await removeWaitingMessage(sessionId, seq);
        onChange(null);
      } else {
        onChange(await editWaitingMessage(sessionId, seq, edit));
        setWords(null);
      }
    } catch (failed) {
      setError(failed instanceof ApiError ? failed.message : "Lost contact with the server.");
    } finally {
      setSaving(false);
      onRefresh();
    }
  }

  function save(event: FormEvent) {
    event.preventDefault();
    if (words !== null) void change(words);
  }

  return (
    <>
      {waiting && !sendingNow && <span className="visually-hidden">Waiting for the agent</span>}
      {waiting && sendingNow && (
        <div className="waiting-message waiting-message-sending" role="status">
          Sending now…
        </div>
      )}
      {waiting && !sendingNow && (
        <div className="waiting-message">
          {!taken &&
            (words === null ? (
              <>
                {sendable && (
                  <button
                    disabled={saving}
                    aria-label="Send waiting message now"
                    title="The agent reads it at once. Work already being made keeps going."
                    onClick={() => void change(SEND_NOW)}
                  >
                    Send now
                  </button>
                )}
                {editable && (
                  <button
                    disabled={saving}
                    aria-label="Edit waiting message"
                    onClick={() => setWords(text)}
                  >
                    Edit
                  </button>
                )}
                <button
                  disabled={saving}
                  aria-label="Remove waiting message"
                  onClick={() => void change(null)}
                >
                  Remove
                </button>
              </>
            ) : (
              <form className="waiting-message-editor" onSubmit={save}>
                <textarea
                  aria-label="Edit message"
                  value={words}
                  onChange={(event) => setWords(event.target.value)}
                  rows={3}
                  disabled={saving}
                />
                <div>
                  <button type="button" disabled={saving} onClick={() => setWords(null)}>
                    Cancel
                  </button>
                  <button type="submit" disabled={saving}>
                    Save
                  </button>
                </div>
              </form>
            ))}
        </div>
      )}
      {error && (
        <p className="waiting-message-error" role="alert">
          {error}
        </p>
      )}
    </>
  );
}
