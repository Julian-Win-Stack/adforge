import { useEffect, useEffectEvent, useRef, useState } from "react";
import { getStaffNote, saveStaffNote, type FixStatus } from "./api";
import { ChevronIcon, CloseIcon, NoteIcon } from "./icons";
import { Menu } from "./Menu";

/** How long after the last keystroke the note saves itself. */
const SAVE_AFTER_MS = 600;

/** Where the page remembers whether the notes panel is open, from chat to chat. */
const OPEN_KEY = "adforge.staffNotesOpen";

export function notesOpenAtFirst(): boolean {
  try {
    return localStorage.getItem(OPEN_KEY) === "1";
  } catch {
    return false;
  }
}

export function rememberNotesOpen(open: boolean) {
  try {
    if (open) localStorage.setItem(OPEN_KEY, "1");
    else localStorage.removeItem(OPEN_KEY);
  } catch {
    // A browser that keeps nothing opens the panel shut next time.
  }
}

export type SaveState = "idle" | "saving" | "saved" | "failed";

export type StaffNoteBox = {
  text: string;
  state: SaveState;
  change: (text: string) => void;
  /** Saves at once what isn't saved yet: on blur, on close. */
  saveNow: () => void;
};

/** One chat's staff note (#1749): loaded once when the chat opens, then saved about
 * `SAVE_AFTER_MS` after the last keystroke, at once on `saveNow`, and on the way out (the chat
 * closing or the page going away, with keepalive). Nothing the server answers ever rewrites
 * the box after the first load, and the first load never rewrites what was typed before it
 * came. Saves go one at a time, so an older text can't land after a newer one. */
export function useStaffNote(sessionId: string | null): StaffNoteBox {
  const [text, setText] = useState("");
  const [state, setState] = useState<SaveState>("idle");
  const latest = useRef("");
  const saved = useRef("");
  const typed = useRef(false);
  const timer = useRef<number | null>(null);
  const saving = useRef(false);

  useEffect(() => {
    if (sessionId === null) return;
    let live = true;
    getStaffNote(sessionId).then(
      (note) => {
        // An answer without text (an older server) must not break the chat around it.
        if (!live || typed.current || typeof note.text !== "string") return;
        latest.current = saved.current = note.text;
        setText(note.text);
      },
      () => {},
    );
    return () => {
      live = false;
    };
  }, [sessionId]);

  function stopTimer() {
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
  }

  async function save() {
    stopTimer();
    if (sessionId === null || saving.current || latest.current === saved.current) return;
    saving.current = true;
    const sending = latest.current;
    setState("saving");
    try {
      await saveStaffNote(sessionId, { text: sending });
      saved.current = sending;
      setState("saved");
    } catch {
      setState("failed");
      return;
    } finally {
      saving.current = false;
    }
    // Typed while that save was on its way: save the newer text too.
    if (latest.current !== saved.current) await save();
  }

  /** On the way out: no waiting for an answer, so keepalive carries it. */
  const sendUnsaved = useEffectEvent(() => {
    stopTimer();
    if (sessionId === null || latest.current === saved.current) return;
    const sending = latest.current;
    saveStaffNote(sessionId, { text: sending }, { keepalive: true }).then(
      () => (saved.current = sending),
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

  return {
    text,
    state,
    change(next) {
      typed.current = true;
      latest.current = next;
      setText(next);
      stopTimer();
      timer.current = window.setTimeout(() => void save(), SAVE_AFTER_MS);
    },
    saveNow() {
      void save();
    },
  };
}

const SAID: Record<SaveState, string> = {
  idle: "",
  saving: "Saving…",
  saved: "Saved",
  failed: "Not saved. Check your connection.",
};

/** The quiet icon in the chat's top bar that opens the notes panel. A dot says this chat has
 * a note. */
export function NotesButton({
  open,
  noted,
  panelId,
  onToggle,
}: {
  open: boolean;
  noted: boolean;
  panelId: string;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      className="icon-button tap-area chat-notes-button"
      aria-label="My notes"
      title="My notes (only admins see this)"
      aria-expanded={open}
      aria-controls={open ? panelId : undefined}
      onClick={onToggle}
    >
      <NoteIcon />
      {noted && <i className="chat-notes-dot" aria-hidden="true" />}
    </button>
  );
}

/** The right panel with the chat's one note box. */
export function NotesPanel({
  id,
  note,
  onClose,
}: {
  id?: string;
  note: StaffNoteBox;
  onClose: () => void;
}) {
  return (
    <section
      id={id}
      className="notes-panel"
      aria-label="My notes"
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
    >
      <div className="results-panel-head">
        <h2>My notes</h2>
        <button
          type="button"
          className="icon-button results-panel-close tap-area"
          aria-label="Close my notes"
          title="Close"
          onClick={onClose}
        >
          <CloseIcon size={14} />
        </button>
      </div>
      <p className="notes-panel-who">
        Only admin accounts see this. The shop owner and the agent never do.
      </p>
      <textarea
        className="notes-panel-box"
        aria-label="My notes"
        value={note.text}
        onChange={(event) => note.change(event.target.value)}
        onBlur={note.saveNow}
      />
      <p className="notes-panel-state" role="status">
        {SAID[note.state]}
      </p>
    </section>
  );
}

const STATUS_WORDS: Record<FixStatus, string> = { fixing: "Fixing", fixed: "✓ Fixed" };

/** The chip a chat's row in the list shows for its fix status. */
export function FixStatusChip({ status }: { status: FixStatus }) {
  return (
    <span className="session-fix-status" data-status={status}>
      {STATUS_WORDS[status]}
    </span>
  );
}

/** Staff's visible fix status pill in the chat's top bar (#1749): a menu sets Fixing, Fixed
 * or no status, saved at once. The page shows the pick at once (here and on the chat's row,
 * through `onChange`); a save that fails puts back what was there and says so on the pill. */
export function FixStatusPill({
  sessionId,
  status,
  onChange,
}: {
  sessionId: string;
  status: FixStatus | null;
  onChange: (status: FixStatus | null) => void;
}) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [failed, setFailed] = useState(false);

  async function pick(next: FixStatus | null) {
    if (next === status) return;
    const was = status;
    setFailed(false);
    onChange(next);
    try {
      await saveStaffNote(sessionId, { status: next ?? "" });
    } catch {
      onChange(was);
      setFailed(true);
    }
  }

  return (
    <>
      <button
        type="button"
        className="chat-fix-status tap-area"
        data-status={status ?? "none"}
        aria-haspopup="menu"
        aria-expanded={anchor !== null}
        title={failed ? "Couldn't save the status" : "Status (only admins see this)"}
        onClick={(event) => setAnchor(anchor ? null : event.currentTarget)}
      >
        {status ? STATUS_WORDS[status] : "Set status"}
        <ChevronIcon size={14} />
      </button>
      {anchor && (
        <Menu
          anchor={anchor}
          label="Status"
          onClose={() => setAnchor(null)}
          choices={[
            { kind: "heading", label: "Status (only admins see this)" },
            {
              kind: "radio",
              label: "Fixing",
              tone: "warn",
              checked: status === "fixing",
              onPick: () => void pick("fixing"),
            },
            {
              kind: "radio",
              label: "Fixed",
              tone: "ok",
              checked: status === "fixed",
              onPick: () => void pick("fixed"),
            },
            { kind: "separator" },
            {
              kind: "radio",
              label: "No status",
              tone: "quiet",
              checked: status === null,
              onPick: () => void pick(null),
            },
          ]}
        />
      )}
    </>
  );
}
