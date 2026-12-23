import { useEffect, useEffectEvent, useRef, useState, type ReactNode } from "react";
import {
  ApiError,
  DEV_NOTE_DELETED,
  deleteDevNote,
  getDevNote,
  listChatDevNotes,
  listDevNotes,
  saveDevNote,
  type DevNote,
  type DevNoteSpot,
  type MadeOn,
} from "./api";
import { clock } from "./FinishedAd";
import { CloseIcon, CodeIcon, CopyIcon } from "./icons";
import { sessionTitle } from "./sessionTitle";
import type { SaveState } from "./StaffNotes";

/** Staff's dev notes (spec #1974): a private note on one scene, or the whole ad, of one
 * finished video, each with its own link. Only staff see them; the shop owner and the agent
 * never do. */

/** How long after the last keystroke a note saves itself (as the chat's My notes box). */
const SAVE_AFTER_MS = 600;
/** The longest note the server keeps (chat/notes.py MOST_NOTE_CHARACTERS). */
const MOST_NOTE_CHARACTERS = 100_000;
/** How long "Copied" stays on a Copy link button. */
const COPIED_MS = 1500;

export function spotKey({ ad, version, scene }: DevNoteSpot): string {
  return `${ad}:${version ?? "-"}:${scene ?? "all"}`;
}

/** A spot as a dev-note link names it: `?ad=N&version=V&scene=S` on `/chats/<id>`. Null when
 * the address names no ad. */
export function spotInQuery(search = window.location.search): DevNoteSpot | null {
  const query = new URLSearchParams(search);
  const whole = (name: string) => {
    const value = query.get(name);
    return value !== null && /^\d+$/.test(value) && Number(value) > 0 ? Number(value) : null;
  };
  const ad = whole("ad");
  return ad === null ? null : { ad, version: whole("version"), scene: whole("scene") };
}

/** Which dev-note page an address opens: `/dev-notes` (the list, id null) or
 * `/dev-notes/<id>` (one note). Null on any other address. */
export function devNotesInPath(): { note: number | null } | null {
  const found = window.location.pathname.match(/^\/dev-notes(?:\/(\d+))?\/?$/);
  return found ? { note: found[1] ? Number(found[1]) : null } : null;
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

/** "Ad 2 · Version 3 · Scene 4 (0:03 to 0:07)", or "… · Whole ad". */
export function spotLine(note: DevNote, { short = false } = {}): string {
  const parts = [`Ad ${note.ad}`];
  if (note.version !== null) parts.push(short ? `v${note.version}` : `Version ${note.version}`);
  if (note.scene === null) parts.push("Whole ad");
  else if (short || note.start === null || note.end === null) parts.push(`Scene ${note.scene}`);
  else parts.push(`Scene ${note.scene} (${clock(note.start)} to ${clock(note.end)})`);
  return parts.join(" · ");
}

/** One chat's dev notes: loaded once when the chat opens, then kept as each save answers. */
export type ChatDevNotes = {
  get: (spot: DevNoteSpot) => DevNote | undefined;
  /** Whether a spot has a note with words. */
  has: (spot: DevNoteSpot) => boolean;
  /** Whether any spot of the ad has a note with words. */
  hasAny: (ad: number) => boolean;
  save: (spot: DevNoteSpot, text: string, options?: { keepalive?: boolean }) => Promise<DevNote>;
};

export function useChatDevNotes(sessionId: string | null): ChatDevNotes | null {
  const [notes, setNotes] = useState<Map<string, DevNote>>(new Map());

  useEffect(() => {
    if (sessionId === null) return;
    let live = true;
    listChatDevNotes(sessionId).then(
      (found) => {
        if (!live) return;
        // A save answered before the load wins over the load's older copy.
        setNotes((saved) => {
          const all = new Map(found.map((note) => [spotKey(note), note]));
          for (const [key, note] of saved) all.set(key, note);
          return all;
        });
      },
      () => {},
    );
    return () => {
      live = false;
    };
  }, [sessionId]);

  // A note deleted from the Dev notes list leaves this chat too, so its box can't show it.
  useEffect(() => {
    const onDeleted = (event: Event) => {
      const id = (event as CustomEvent<number>).detail;
      setNotes((all) => {
        const kept = new Map([...all].filter(([, note]) => note.id !== id));
        return kept.size === all.size ? all : kept;
      });
    };
    window.addEventListener(DEV_NOTE_DELETED, onDeleted);
    return () => window.removeEventListener(DEV_NOTE_DELETED, onDeleted);
  }, []);

  if (sessionId === null) return null;
  const written = (note: DevNote | undefined) => note !== undefined && note.text.trim() !== "";
  return {
    get: (spot) => notes.get(spotKey(spot)),
    has: (spot) => written(notes.get(spotKey(spot))),
    hasAny: (ad) => [...notes.values()].some((note) => note.ad === ad && written(note)),
    async save(spot, text, { keepalive = false } = {}) {
      const saved = await saveDevNote(sessionId, spot, text, { keepalive });
      setNotes((all) => new Map(all).set(spotKey(spot), saved));
      return saved;
    },
  };
}

const SAID: Record<SaveState, string> = {
  idle: "",
  saving: "Saving…",
  saved: "Saved",
  failed: "Not saved. Check your connection.",
};

/** The box for one spot's dev note. Typing saves about `SAVE_AFTER_MS` after the last
 * keystroke, at once on blur, and on the way out; saves go one at a time, so an older text
 * can't land after a newer one. Mount it with `key={spotKey(spot)}`. */
export function DevNoteBox({
  spot,
  notes,
  label,
}: {
  spot: DevNoteSpot;
  notes: ChatDevNotes;
  /** Says which spot, for the box's name: "Dev note on scene 2". */
  label: string;
}) {
  const stored = notes.get(spot);
  // A note written on this spot before the ad had a video stays readable once it has one.
  const before = spot.version === null ? undefined : notes.get({ ...spot, version: null });
  const [text, setText] = useState(stored?.text ?? "");
  const [state, setState] = useState<SaveState>("idle");
  const latest = useRef(text);
  const saved = useRef(stored?.text ?? "");
  const typed = useRef(false);
  const timer = useRef<number | null>(null);
  const saving = useRef(false);

  // The chat's notes can arrive after the box shows: their text, unless something was typed.
  if (!typed.current && stored !== undefined && stored.text !== saved.current) {
    saved.current = latest.current = stored.text;
    setText(stored.text);
  }

  function stopTimer() {
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
  }

  async function save() {
    stopTimer();
    if (saving.current || latest.current === saved.current) return;
    saving.current = true;
    const sending = latest.current;
    setState("saving");
    try {
      await notes.save(spot, sending);
      saved.current = sending;
      setState("saved");
    } catch {
      setState("failed");
      return;
    } finally {
      saving.current = false;
    }
    if (latest.current !== saved.current) await save();
  }

  /** On the way out: no waiting for an answer, so keepalive carries it. */
  const sendUnsaved = useEffectEvent(() => {
    stopTimer();
    if (latest.current === saved.current) return;
    const sending = latest.current;
    notes.save(spot, sending, { keepalive: true }).then(
      () => {
        saved.current = sending;
      },
      () => {},
    );
  });

  useEffect(() => {
    const onPageHide = () => sendUnsaved();
    window.addEventListener("pagehide", onPageHide);
    return () => {
      window.removeEventListener("pagehide", onPageHide);
      sendUnsaved();
    };
  }, []);

  return (
    <div className="dev-note" role="group" aria-label={label}>
      <div className="dev-note-head">
        <span className="dev-note-label">
          <CodeIcon size={14} /> Dev note
        </span>
        <span className="dev-note-who">Only admins see this.</span>
        {stored && <CopyLinkButton link={stored.links.page} />}
      </div>
      <textarea
        className="dev-note-box"
        aria-label={label}
        placeholder="What this ad or scene is testing, or what went wrong"
        value={text}
        maxLength={MOST_NOTE_CHARACTERS}
        rows={3}
        onChange={(event) => {
          typed.current = true;
          latest.current = event.target.value;
          setText(event.target.value);
          stopTimer();
          timer.current = window.setTimeout(() => void save(), SAVE_AFTER_MS);
        }}
        onBlur={() => void save()}
      />
      <p className="dev-note-state" role="status">
        {SAID[state]}
      </p>
      {before && before.text.trim() !== "" && (
        <div className="dev-note-before">
          <span>Written before the first video:</span>
          <p>{before.text}</p>
          <CopyLinkButton link={before.links.page} />
        </div>
      )}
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

/** Where Go to chat lands: the chat, and the spot to open in it. */
export type ChatSpot = { chat: string; spot: DevNoteSpot };

/** One note's page: where it is, its words, which code made the video, and the video playing
 * from the scene's start. */
export function DevNotePage({
  id,
  onClose,
  onGoToChat,
  onBack,
}: {
  id: number;
  onClose: () => void;
  onGoToChat: (to: ChatSpot) => void;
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
            <strong>{sessionTitle(note.chat, { staff: true })}</strong> · {spotLine(note)}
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
              aria-label={note.links.video ? "The ad's video" : "The scene's newest clip"}
            />
          ) : (
            <p className="dev-note-none">This ad has no video yet.</p>
          )}
          <div className="dev-note-actions">
            {note.chat.id && (
              <button
                type="button"
                className="text-button primary tap-area"
                onClick={() =>
                  onGoToChat({
                    chat: note.chat.id as string,
                    spot: { ad: note.ad, version: note.version, scene: note.scene },
                  })
                }
              >
                Go to chat
              </button>
            )}
            <CopyLinkButton link={note.links.page} />
          </div>
        </>
      )}
    </DevDialog>
  );
}

type Filter = "all" | "whole" | "scenes";

/** Every dev note with words on this machine, newest first, filtered by kind. */
export function DevNotesList({
  onClose,
  onOpen,
}: {
  onClose: () => void;
  onOpen: (id: number) => void;
}) {
  const [notes, setNotes] = useState<DevNote[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  /** The note whose Delete was pressed, waiting for the second press. */
  const [removing, setRemoving] = useState<number | null>(null);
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

  async function remove(id: number) {
    setSendingRemoval(true);
    setRemovalProblem(false);
    try {
      await deleteDevNote(id);
      setNotes((all) => (all ?? []).filter((note) => note.id !== id));
      setRemoving(null);
    } catch {
      setRemovalProblem(true);
    } finally {
      setSendingRemoval(false);
    }
  }

  const shown = (notes ?? []).filter((note) =>
    filter === "all" ? true : filter === "whole" ? note.scene === null : note.scene !== null,
  );
  const choices: [Filter, string][] = [
    ["all", "All"],
    ["whole", "Whole ad"],
    ["scenes", "Scenes"],
  ];
  return (
    <DevDialog label="Dev notes" className="dev-notes-list" onClose={onClose}>
      <div className="activity-filter" role="group" aria-label="Show">
        {choices.map(([value, words]) => (
          <button
            key={value}
            type="button"
            className="activity-filter-choice tap-area"
            aria-pressed={filter === value}
            onClick={() => setFilter(value)}
          >
            {words}
          </button>
        ))}
      </div>
      {error && (
        <p className="dev-note-problem" role="alert">
          {error}
        </p>
      )}
      {notes && shown.length === 0 && <p className="dev-note-none">No dev notes yet.</p>}
      <ul className="dev-notes-rows">
        {shown.map((note) => (
          <li key={note.id}>
            <button
              type="button"
              className="dev-notes-row"
              aria-label={`Open the note on ${sessionTitle(note.chat, { staff: true })}, ${spotLine(note, { short: true })}`}
              onClick={() => onOpen(note.id)}
            >
              {note.links.picture ? <img src={note.links.picture} alt="" loading="lazy" /> : <i />}
              <span className="dev-notes-row-words">
                <span className="dev-notes-row-top">
                  {new Date(note.updated_at).toLocaleDateString(undefined, {
                    month: "short",
                    day: "numeric",
                  })}{" "}
                  · {sessionTitle(note.chat, { staff: true })} · {spotLine(note, { short: true })}
                </span>
                <span className="dev-notes-row-text">{note.text.split("\n")[0]}</span>
              </span>
            </button>
            <CopyLinkButton link={note.links.page} />
            <button
              type="button"
              className="dev-note-copy dev-note-delete tap-area"
              aria-label={`Delete the note on ${sessionTitle(note.chat, { staff: true })}, ${spotLine(note, { short: true })}`}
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
