import { useState, type FormEvent } from "react";
import { ApiError, editWaitingMessage, removeWaitingMessage, type Message } from "./api";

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
      {waiting && (
        <div className="waiting-message">
          <span className="message-waiting">waiting</span>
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
        <p className="message-waiting" role="alert">
          {error}
        </p>
      )}
    </>
  );
}
