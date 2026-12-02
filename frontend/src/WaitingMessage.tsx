import { useState, type FormEvent } from "react";
import { ApiError, editWaitingMessage, removeWaitingMessage, type Message } from "./api";

/** How an owner's message row looks while it waits for the Producer: dimmed, with Edit and
 * Remove under it once pointed at, focused or tapped; once read, it brightens with a short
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

export function WaitingMessage({
  sessionId,
  seq,
  text,
  editable,
  waiting,
  taken,
  onChange,
  onRefresh,
}: {
  sessionId: string;
  seq: number;
  text: string;
  editable: boolean;
  waiting: boolean;
  taken: boolean;
  onChange: (message: Message | null) => void;
  onRefresh: () => void;
}) {
  const [words, setWords] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function change(edit: string | null) {
    setSaving(true);
    setError("");
    try {
      if (edit === null) {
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
      {waiting && <span className="visually-hidden">Waiting for the agent</span>}
      {waiting && (
        <div className="waiting-message">
          {!taken &&
            (words === null ? (
              <>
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
