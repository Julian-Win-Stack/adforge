import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import {
  ApiError,
  DEV_NOTE_DELETED,
  deleteDevNote,
  getChatDevNote,
  getDevNote,
  listDevNotes,
  saveChatDevNote,
  type AdOnScreen,
  type DevNote,
  type MadeOn,
} from "./api";
import { CloseIcon, CodeIcon, CopyIcon } from "./icons";
import { sessionTitle } from "./sessionTitle";
import type { SaveState } from "./StaffNotes";

/** Staff's dev notes (spec #1974): one private note per chat, about its ads, with its own link.
 * Each save remembers the ad and version on screen. Only staff see it; the shop owner and the
 * agent never do. */

/** How long after the last keystroke a note saves itself (as the chat's My notes box). */
const SAVE_AFTER_MS = 600;
/** The longest note the server keeps (chat/notes.py MOST_NOTE_CHARACTERS). */
const MOST_NOTE_CHARACTERS = 100_000;
/** How long "Copied" stays on a Copy link button. */
const COPIED_MS = 1500;

/** The ad and version a dev-note link names: `?ad=N&version=V` on `/chats/<id>`. Null when the
 * address names no ad. */
export function adInQuery(search = window.location.search): AdOnScreen | null {
  const query = new URLSearchParams(search);
  const whole = (name: string) => {
    const value = query.get(name);
    return value !== null && /^\d+$/.test(value) && Number(value) > 0 ? Number(value) : null;
  };
  const ad = whole("ad");
  return ad === null ? null : { ad, version: whole("version") };
}

/** Which dev-note page an address opens: `/dev-notes` (the list, id null) or
 * `/dev-notes/<id>` (one note: its chat's id, or an old link's number). Null on any other
 * address. */
export function devNotesInPath(): { note: string | null } | null {
  const found = window.location.pathname.match(/^\/dev-notes(?:\/(\d+|[0-9a-f-]{36}))?\/?$/);
  return found ? { note: found[1] ?? null } : null;
}

/** "Made on prototype · try-x · 1a2b3c4 · Dec 20, 3:04 AM", or blank parts left out. */
export function madeOnLine(made: MadeOn): string {
  const when = new Date(made.at).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
  return [
    `Made on ${made.machine || "an unnamed machine"}`,
    made.branch,
    made.commit.slice(0, 7),
    when,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** The ad and version a note was last typed on, as " · Ad 2 · Version 3" (short: "v3"). Empty
 * when not known. */
function typedOn({ ad, version }: DevNote, { short = false } = {}): string {
  if (ad === null) return "";
  if (version === null) return ` · Ad ${ad}`;
  return ` · Ad ${ad} · ${short ? "v" : "Version "}${version}`;
}

/** The open chat's dev note. It lives with the chat, not with its box, so another ad, another
 * version or a new one arriving never touches the words. */
export type ChatDevNote = {
  text: string;
  state: SaveState;
  /** The note as the server last had it: null when there is none, or it isn't loaded. */
  stored: DevNote | null;
  /** Typing waits for the note, so it can't replace words not seen yet. */
  loading: "loading" | "failed" | null;
  /** Whether the box shows: staff's choice, else when the note has words. */
  open: boolean;
  setOpen: (open: boolean) => void;
  change: (text: string, onScreen: AdOnScreen) => void;
  /** Saves at once what isn't saved yet. */
  saveNow: () => void;
};

type Typed = { text: string; onScreen: AdOnScreen };

/** What was typed in each chat and isn't known to be saved, with what was on screen at the last
 * keystroke. It is kept by chat, outside the page's parts, so leaving a chat, coming back and
 * opening it anew all go on from the newest words. */
const unsaved = new Map<string, Typed>();
/** The saving under way in each chat, until nothing is left to save or a save fails. */
const saving = new Map<string, Promise<void>>();
/** The open chat's box, told how its saves go. */
const watching = new Map<string, (state: SaveState, stored?: DevNote) => void>();

/** Saves a chat's unsaved words, one save at a time, so an older text can't land after a newer
 * one. Words typed while a save is on its way go next. */
function saveWords(chat: string): Promise<void> {
  const under = saving.get(chat);
  if (under) return under;
  if (!unsaved.has(chat)) return Promise.resolve();
  const all = saveAll(chat).finally(() => saving.delete(chat));
  saving.set(chat, all);
  return all;
}

async function saveAll(chat: string): Promise<void> {
  for (let sending = unsaved.get(chat); sending; sending = unsaved.get(chat)) {
    watching.get(chat)?.("saving");
    let stored: DevNote;
    try {
      stored = await saveChatDevNote(chat, sending.text, sending.onScreen);
    } catch {
      if (unsaved.has(chat)) watching.get(chat)?.("failed");
      return;
    }
    // Deleted meanwhile: the answer is about a note that is gone.
    if (!unsaved.has(chat)) return;
    if (unsaved.get(chat) === sending) unsaved.delete(chat);
    watching.get(chat)?.("saved", stored);
  }
}

// The page going away waits for no answer, so keepalive carries what is left. Should the page
// live on, a save still under way sends the words again, after its own older ones.
window.addEventListener("pagehide", () => {
  for (const [chat, sending] of unsaved) {
    saveChatDevNote(chat, sending.text, sending.onScreen, { keepalive: true }).then(
      () => {
        if (!saving.has(chat) && unsaved.get(chat) === sending) unsaved.delete(chat);
      },
      () => {},
    );
  }
});

// A deleted note's words are never saved again.
window.addEventListener(DEV_NOTE_DELETED, (event) => {
  unsaved.delete((event as CustomEvent<string>).detail);
});

/** One chat's dev note: loaded when the chat opens, unless it has unsaved words, then saved
 * about `SAVE_AFTER_MS` after the last keystroke, at once on `saveNow`, and on the way out. */
export function useChatDevNote(sessionId: string | null): ChatDevNote | null {
  const [left] = useState(() => (sessionId === null ? undefined : unsaved.get(sessionId)));
  const [text, setText] = useState(left?.text ?? "");
  const [state, setState] = useState<SaveState>("idle");
  const [stored, setStored] = useState<DevNote | null>(null);
  const [loading, setLoading] = useState<ChatDevNote["loading"]>(left ? null : "loading");
  const [choice, setChoice] = useState<boolean | null>(null);
  const timer = useRef<number | null>(null);

  function stopTimer() {
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
  }

  useEffect(() => {
    if (sessionId === null) return;
    const watch = (now: SaveState, saved?: DevNote) => {
      setState(now);
      if (saved) setStored(saved);
    };
    // Deleted from the Dev notes list: it leaves the open chat too.
    const onDeleted = (event: Event) => {
      if ((event as CustomEvent<string>).detail !== sessionId) return;
      setStored(null);
      setText("");
      setState("idle");
      setChoice(null);
    };
    watching.set(sessionId, watch);
    window.addEventListener(DEV_NOTE_DELETED, onDeleted);
    return () => {
      if (watching.get(sessionId) === watch) watching.delete(sessionId);
      window.removeEventListener(DEV_NOTE_DELETED, onDeleted);
      stopTimer();
      void saveWords(sessionId);
    };
  }, [sessionId]);

  useEffect(() => {
    if (sessionId === null) return;
    if (left) {
      void saveWords(sessionId);
      return;
    }
    let live = true;
    getChatDevNote(sessionId).then(
      (note) => {
        if (!live) return;
        setStored(note);
        setText(note?.text ?? "");
        setLoading(null);
      },
      () => {
        if (live) setLoading("failed");
      },
    );
    return () => {
      live = false;
    };
  }, [sessionId, left]);

  if (sessionId === null) return null;
  return {
    text,
    state,
    stored,
    loading,
    open: choice ?? text.trim() !== "",
    setOpen: setChoice,
    change(next, onScreen) {
      unsaved.set(sessionId, { text: next, onScreen });
      setText(next);
      // Emptied by hand, it stays open.
      setChoice(true);
      stopTimer();
      timer.current = window.setTimeout(() => void saveWords(sessionId), SAVE_AFTER_MS);
    },
    saveNow() {
      stopTimer();
      void saveWords(sessionId);
    },
  };
}

const SAID: Record<SaveState, string> = {
  idle: "",
  saving: "Saving…",
  saved: "Saved",
  failed: "Not saved. Check your connection.",
};

/** The caret of a box taken away while typed in, for the one that takes its place at once: the
 * ad's view is drawn anew when its scenes change or another ad comes up. */
let caret: { start: number; end: number } | null = null;

/** What the box and the icon that opens it are called. */
export const DEV_NOTE_NAME = "Dev note on this chat";

/** The box for the chat's dev note, under the ad and version on screen. */
export function DevNoteBox({ note, onScreen }: { note: ChatDevNote; onScreen: AdOnScreen }) {
  const box = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const element = box.current;
    if (element === null) return;
    if (caret !== null) {
      element.focus({ preventScroll: true });
      element.setSelectionRange(caret.start, caret.end);
    }
    return () => {
      if (document.activeElement !== element) return;
      caret = { start: element.selectionStart, end: element.selectionEnd };
      queueMicrotask(() => {
        caret = null;
      });
    };
  }, []);

  return (
    <div className="dev-note" role="group" aria-label={DEV_NOTE_NAME}>
      <div className="dev-note-head">
        <span className="dev-note-label">
          <CodeIcon size={14} /> Dev note
        </span>
        <span className="dev-note-who">Only admins see this.</span>
        {note.stored && <CopyLinkButton link={note.stored.links.page} />}
      </div>
      <textarea
        ref={box}
        className="dev-note-box"
        aria-label={DEV_NOTE_NAME}
        placeholder="What this ad or scene is testing, or what went wrong"
        value={note.text}
        readOnly={note.loading !== null}
        maxLength={MOST_NOTE_CHARACTERS}
        rows={3}
        onChange={(event) => note.change(event.target.value, onScreen)}
        onBlur={note.saveNow}
      />
      <p className="dev-note-state" role="status">
        {note.loading === "failed" ? "Couldn't load the note. Refresh the page." : SAID[note.state]}
      </p>
    </div>
  );
}

/** Copies a note's link; says Copied for a moment. */
export function CopyLinkButton({ link }: { link: string }) {
  const [shown, setShown] = useState<"copied" | "failed" | null>(null);
  useEffect(() => {
    if (shown === null) return;
    const back = window.setTimeout(() => setShown(null), COPIED_MS);
    return () => window.clearTimeout(back);
  }, [shown]);
  return (
    <button
      type="button"
      className="dev-note-copy tap-area"
      onClick={(event) => {
        event.stopPropagation();
        navigator.clipboard.writeText(link).then(
          () => setShown("copied"),
          () => setShown("failed"),
        );
      }}
    >
      <CopyIcon size={13} />
      {shown === "copied" ? "Copied" : shown === "failed" ? "Couldn't copy" : "Copy link"}
    </button>
  );
}

/** The dialog frame shared by the note page and the list. */
function DevDialog({
  label,
  className,
  onClose,
  children,
}: {
  label: string;
  className: string;
  onClose: () => void;
  children: ReactNode;
}) {
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    return () => before?.focus();
  }, []);
  return (
    <div className="dialog-backdrop" onMouseDown={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label={label}
        className={`invite-dialog ${className}`}
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            onClose();
          }
        }}
      >
        <div className="invite-dialog-head">
          <h2>{label}</h2>
          <button
            type="button"
            className="icon-button tap-area"
            aria-label="Close"
            onClick={onClose}
          >
            <CloseIcon size={14} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

/** Where Go to chat lands: the chat, and the ad and version to open in it, when known. */
export type ChatAd = { chat: string; onScreen: AdOnScreen | null };

/** One note's page: its chat, its words, and the video last typed on with the code that made it. */
export function DevNotePage({
  id,
  onClose,
  onGoToChat,
  onBack,
}: {
  id: string;
  onClose: () => void;
  onGoToChat: (to: ChatAd) => void;
  /** Back to the list, when the page was opened from it. */
  onBack?: () => void;
}) {
  const [note, setNote] = useState<DevNote | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    getDevNote(id).then(
      (found) => {
        if (live) setNote(found);
      },
      (problem: unknown) => {
        if (!live) return;
        setError(
          problem instanceof ApiError
            ? "This note isn't on this machine, or couldn't be read."
            : "Couldn't load the note.",
        );
      },
    );
    return () => {
      live = false;
    };
  }, [id]);

  const video = note?.links.video || note?.links.clip || "";
  return (
    <DevDialog label="Dev note" className="dev-note-page" onClose={onClose}>
      {onBack && (
        <button type="button" className="dev-note-back tap-area" onClick={onBack}>
          ← All dev notes
        </button>
      )}
      {error && (
        <p className="dev-note-problem" role="alert">
          {error}
        </p>
      )}
      {note && (
        <>
          <p className="dev-note-where">
            <strong>{sessionTitle(note.chat, { staff: true })}</strong>
            {typedOn(note)}
            <span> · on {note.machine}</span>
          </p>
          {note.stamp && <p className="dev-note-stamp">{madeOnLine(note.stamp)}</p>}
          <p className="dev-note-text">{note.text || "(empty note)"}</p>
          {video ? (
            <video
              className="dev-note-video"
              src={video}
              controls
              playsInline
              preload="metadata"
              aria-label={note.links.video ? "The ad's video" : "The ad's newest clip"}
            />
          ) : (
            note.ad !== null && <p className="dev-note-none">This ad has no video yet.</p>
          )}
          <div className="dev-note-actions">
            <button
              type="button"
              className="text-button primary tap-area"
              onClick={() =>
                onGoToChat({
                  chat: note.chat.id,
                  onScreen: note.ad === null ? null : { ad: note.ad, version: note.version },
                })
              }
            >
              Go to chat
            </button>
            <CopyLinkButton link={note.links.page} />
          </div>
        </>
      )}
    </DevDialog>
  );
}

/** Every chat's dev note with words on this machine, newest first. */
export function DevNotesList({
  onClose,
  onOpen,
}: {
  onClose: () => void;
  onOpen: (id: string) => void;
}) {
  const [notes, setNotes] = useState<DevNote[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** The note whose Delete was pressed, waiting for the second press. */
  const [removing, setRemoving] = useState<string | null>(null);
  const [sendingRemoval, setSendingRemoval] = useState(false);
  const [removalProblem, setRemovalProblem] = useState(false);
  useEffect(() => {
    let live = true;
    listDevNotes().then(
      (found) => {
        if (live) setNotes(found);
      },
      () => {
        if (live) setError("Couldn't load the dev notes.");
      },
    );
    return () => {
      live = false;
    };
  }, []);

  async function remove(id: string) {
    setSendingRemoval(true);
    setRemovalProblem(false);
    try {
      // A save on its way could land after the delete and make the note again.
      await saving.get(id);
      await deleteDevNote(id);
      setNotes((all) => (all ?? []).filter((note) => note.id !== id));
      setRemoving(null);
    } catch {
      setRemovalProblem(true);
    } finally {
      setSendingRemoval(false);
    }
  }

  return (
    <DevDialog label="Dev notes" className="dev-notes-list" onClose={onClose}>
      {error && (
        <p className="dev-note-problem" role="alert">
          {error}
        </p>
      )}
      {notes?.length === 0 && <p className="dev-note-none">No dev notes yet.</p>}
      <ul className="dev-notes-rows">
        {notes?.map((note) => (
          <li key={note.id}>
            <button
              type="button"
              className="dev-notes-row"
              aria-label={`Open the note on ${sessionTitle(note.chat, { staff: true })}${typedOn(note, { short: true })}`}
              onClick={() => onOpen(note.id)}
            >
              {note.links.picture ? <img src={note.links.picture} alt="" loading="lazy" /> : <i />}
              <span className="dev-notes-row-words">
                <span className="dev-notes-row-top">
                  {new Date(note.updated_at).toLocaleDateString(undefined, {
                    month: "short",
                    day: "numeric",
                  })}{" "}
                  · {sessionTitle(note.chat, { staff: true })}
                  {typedOn(note, { short: true })}
                </span>
                <span className="dev-notes-row-text">{note.text.split("\n")[0]}</span>
              </span>
            </button>
            <CopyLinkButton link={note.links.page} />
            <button
              type="button"
              className="dev-note-copy dev-note-delete tap-area"
              aria-label={`Delete the note on ${sessionTitle(note.chat, { staff: true })}${typedOn(note, { short: true })}`}
              disabled={removing === note.id || sendingRemoval}
              onClick={() => {
                setRemoving(note.id);
                setRemovalProblem(false);
              }}
            >
              Delete
            </button>
            {removing === note.id && (
              <div
                className="sidebar-confirmation dev-notes-confirm"
                role="group"
                aria-label="Delete dev note"
              >
                <p>Delete this note? Its link stops working.</p>
                {removalProblem && <p role="alert">Couldn't delete it. Try again.</p>}
                <div className="sidebar-confirmation-actions">
                  <button
                    type="button"
                    className="text-button"
                    disabled={sendingRemoval}
                    onClick={() => {
                      setRemoving(null);
                      setRemovalProblem(false);
                    }}
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    className="text-button danger"
                    disabled={sendingRemoval}
                    onClick={() => void remove(note.id)}
                  >
                    Delete
                  </button>
                </div>
              </div>
            )}
          </li>
        ))}
      </ul>
    </DevDialog>
  );
}
