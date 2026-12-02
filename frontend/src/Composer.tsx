import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
  type RefObject,
} from "react";
import { ApiError, type PassageReply, type SendAs } from "./api";
import { MAX_PASSAGES, ReplyToSelection } from "./Passages";
import { ATTACHMENT_TYPES, pastedPhotos } from "./photos";
import { ArrowUpIcon, CloseIcon, PlusIcon, ReturnIcon, SquareIcon } from "./icons";

/** The one box the whole app is driven from: free text, and photos when there are any.
 * It stays open while the agent works, so the user is never locked out of answering. Its one
 * round button sends, or, while the agent works and the box is empty, pauses; a message sent
 * while the agent works waits for it, so the button shows a return arrow then. */
export function Composer({
  thread,
  text,
  onChange,
  onSend,
  onPause,
  working,
  placeholder,
}: {
  thread: RefObject<HTMLDivElement | null>;
  text: string;
  onChange: (text: string) => void;
  onSend: (text: string, photos: File[], as?: SendAs) => Promise<void>;
  /** Offered while there is work to pause; the button stays until the pause notice lands. */
  onPause?: () => Promise<void>;
  /** Whether the agent is working, as the chat's status line says. */
  working: boolean;
  placeholder: string;
}) {
  const [photos, setPhotos] = useState<File[]>([]);
  const [passages, setPassages] = useState<(PassageReply & { id: number })[]>([]);
  const nextPassage = useRef(0);
  const [sending, setSending] = useState(false);
  const [pausing, setPausing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const photoInput = useRef<HTMLInputElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);

  // The box grows with what's typed, up to a few lines, then scrolls.
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [text]);

  const hasSomething = text.trim().length > 0 || photos.length > 0 || passages.length > 0;
  const canSend =
    !sending &&
    (passages.length > 0
      ? passages.every(({ comment }) => Boolean(comment.trim()))
      : text.trim().length > 0 || photos.length > 0);
  const look: "send" | "pause" | "queue" = hasSomething
    ? working
      ? "queue"
      : "send"
    : onPause
      ? "pause"
      : "send";
  const busy = sending || pausing;

  async function submit(event?: FormEvent) {
    event?.preventDefault();
    if (!canSend) return;
    setSending(true);
    setError(null);
    try {
      await onSend(text, photos, {
        passages: passages.map(({ message, text, comment }) => ({ message, text, comment })),
      });
      onChange("");
      setPassages([]);
      setPhotos([]);
      if (photoInput.current) photoInput.current.value = "";
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't reach the server. Try again.");
    } finally {
      setSending(false);
    }
  }

  async function pause() {
    if (!onPause || pausing) return;
    setPausing(true);
    setError(null);
    try {
      await onPause();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't reach the server. Try again.");
    } finally {
      setPausing(false);
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    }
  }

  function addPhotos(picked: Iterable<File> | null) {
    const files = Array.from(picked ?? []);
    if (files.length === 0) return;
    setPhotos((have) => [...have, ...files]);
  }

  function dropPhoto(index: number) {
    setPhotos((have) => have.filter((_, i) => i !== index));
    if (photoInput.current) photoInput.current.value = "";
  }

  return (
    <form className="composer" onSubmit={submit}>
      {!sending && passages.length < MAX_PASSAGES && (
        <ReplyToSelection
          thread={thread}
          onReply={(passage) => {
            const id = nextPassage.current++;
            setPassages((have) => [...have, { ...passage, id, comment: "" }]);
          }}
        />
      )}
      {passages.length > 0 && (
        <div className="passage-drafts">
          {passages.map(({ id, text, comment }, index) => (
            <div className="passage-draft" key={id}>
              <blockquote className="passage-quote" title={text}>
                {text}
              </blockquote>
              <button
                type="button"
                className="icon-button"
                aria-label={`Remove passage ${index + 1}`}
                disabled={sending}
                onClick={() => setPassages((have) => have.filter((passage) => passage.id !== id))}
              >
                <CloseIcon size={15} />
              </button>
              <textarea
                aria-label={`Comment on passage ${index + 1}`}
                placeholder="Add a comment…"
                value={comment}
                onChange={(event) => {
                  const comment = event.target.value;
                  setPassages((have) =>
                    have.map((passage) => (passage.id === id ? { ...passage, comment } : passage)),
                  );
                }}
                rows={1}
                autoFocus
                disabled={sending}
              />
            </div>
          ))}
        </div>
      )}
      <textarea
        ref={box}
        aria-label="Message"
        placeholder={placeholder}
        value={text}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={onKeyDown}
        onPaste={(event) => addPhotos(pastedPhotos(event))}
        rows={1}
      />
      {error && (
        <p role="alert" className="notice info inline">
          {error}
        </p>
      )}
      <div className="composer-row">
        <input
          ref={photoInput}
          className="visually-hidden"
          aria-label="Photos"
          type="file"
          multiple
          accept={ATTACHMENT_TYPES.join(",")}
          onChange={(event) => addPhotos(event.target.files)}
          tabIndex={-1}
        />
        <button
          type="button"
          className="attach"
          aria-label="Attach photos"
          title="Attach photos or videos"
          onClick={() => photoInput.current?.click()}
        >
          <PlusIcon />
          {photos.length > 0 && <span className="count">{photos.length}</span>}
        </button>
        <div className="chips">
          {photos.map((photo, index) => (
            <span key={`${photo.name}-${index}`} className="chip">
              <span>{photo.name}</span>
              <button
                type="button"
                aria-label={`Remove ${photo.name}`}
                onClick={() => dropPhoto(index)}
              >
                <CloseIcon />
              </button>
            </span>
          ))}
        </div>
        {look === "pause" ? (
          <button
            type="button"
            className="send"
            data-look="pause"
            aria-label="Pause"
            title="Stop starting new work until you write"
            onClick={pause}
            disabled={busy}
          >
            {pausing ? <span className="spinner" /> : <SquareIcon />}
          </button>
        ) : (
          <button
            type="submit"
            className="send"
            data-look={look}
            aria-label={look === "queue" ? "Send, the agent reads it next" : "Send"}
            disabled={busy || !canSend}
          >
            {sending ? (
              <span className="spinner" />
            ) : look === "queue" ? (
              <ReturnIcon />
            ) : (
              <ArrowUpIcon />
            )}
          </button>
        )}
      </div>
    </form>
  );
}
