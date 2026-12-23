import { createPortal } from "react-dom";
import { useEffect, useEffectEvent, useRef, useState } from "react";
import {
  addStaffStatus,
  ApiError,
  changeStaffStatus,
  getStaffNote,
  removeStaffStatus,
  saveStaffNote,
  STATUS_TONES,
  type StaffStatus,
  type StatusTone,
} from "./api";
import { ChevronIcon, CloseIcon, NoteIcon } from "./icons";
import { Menu, type MenuChoice } from "./Menu";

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

/** Text sent on the way out of a chat whose save hasn't been answered yet, by chat. Coming
 * back to that chat before the answer starts from this text rather than the server's older
 * one, and saves it again, so the older text can't win. */
const unconfirmed = new Map<string, string>();

/** The longest note the server keeps (chat/notes.py MOST_NOTE_CHARACTERS). */
const MOST_NOTE_CHARACTERS = 100_000;

/** One chat's staff note (#1749): loaded once when the chat opens, then saved about
 * `SAVE_AFTER_MS` after the last keystroke, at once on `saveNow`, and on the way out (the chat
 * closing or the page going away, with keepalive). Nothing the server answers ever rewrites
 * the box after the first load, and the first load never rewrites what was typed before it
 * came. Saves go one at a time, so an older text can't land after a newer one. */
export function useStaffNote(sessionId: string | null): StaffNoteBox {
  // Text this chat was left with whose save hasn't been answered yet: it wins over the load.
  const [left] = useState(() => (sessionId === null ? undefined : unconfirmed.get(sessionId)));
  const [text, setText] = useState(left ?? "");
  const [state, setState] = useState<SaveState>("idle");
  const latest = useRef(left ?? "");
  const saved = useRef("");
  const typed = useRef(left !== undefined);
  const timer = useRef<number | null>(null);
  const saving = useRef(false);

  useEffect(() => {
    if (sessionId === null) return;
    if (left !== undefined) {
      saveLeftText();
      return;
    }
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
  }, [sessionId, left]);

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
      if (unconfirmed.get(sessionId) === sending) unconfirmed.delete(sessionId);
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

  const saveLeftText = useEffectEvent(() => void save());

  /** On the way out: no waiting for an answer, so keepalive carries it. */
  const sendUnsaved = useEffectEvent(() => {
    stopTimer();
    if (sessionId === null || latest.current === saved.current) return;
    const sending = latest.current;
    unconfirmed.set(sessionId, sending);
    saveStaffNote(sessionId, { text: sending }, { keepalive: true }).then(
      () => {
        saved.current = sending;
        if (unconfirmed.get(sessionId) === sending) unconfirmed.delete(sessionId);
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
      <span className="chat-notes-word">Notes</span>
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
        maxLength={MOST_NOTE_CHARACTERS}
        onChange={(event) => note.change(event.target.value)}
        onBlur={note.saveNow}
      />
      <p className="notes-panel-state" role="status">
        {SAID[note.state]}
      </p>
    </section>
  );
}

/** The chip a chat's row in the list shows for its status. */
export function StatusChip({ status }: { status: StaffStatus }) {
  return (
    <span className="session-fix-status" data-tone={status.tone} title={status.name}>
      {status.name}
    </span>
  );
}

/** Staff's visible status pill in the chat's top bar (#1749): a menu ticks any number of the
 * statuses staff made on or off, or clears them all, each saved at once, and opens the box
 * that edits the statuses. The menu stays open while ticking. The page shows each change at
 * once (here and on the chat's row, through `onChange`); saves go one at a time with the
 * newest ticks, and one that fails puts back what was saved and says so on the pill. */
export function FixStatusPill({
  sessionId,
  picked,
  statuses,
  onChange,
  onSaved,
  onStatusesChanged,
}: {
  sessionId: string;
  /** The ids of the chat's statuses, in the menu's order. */
  picked: number[];
  statuses: StaffStatus[];
  onChange: (picked: number[]) => void;
  /** The server has the ticks. */
  onSaved?: () => void;
  onStatusesChanged: (change: StatusesChange) => void;
}) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [editing, setEditing] = useState(false);
  const [failed, setFailed] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  // What the server last saved and the newest ticks: a failed save puts back the saved ones.
  const savedPicks = useRef(picked);
  const wanted = useRef(picked);
  const saving = useRef(false);
  // The list can bring the chat's statuses after the pill shows: that is what the server holds.
  useEffect(() => {
    if (!saving.current) savedPicks.current = wanted.current = picked;
  }, [picked]);

  async function save() {
    if (saving.current) return;
    saving.current = true;
    try {
      while (!sameIds(wanted.current, savedPicks.current)) {
        const sending = wanted.current;
        await saveStaffNote(sessionId, { statuses: sending });
        savedPicks.current = sending;
      }
      onSaved?.();
    } catch {
      wanted.current = savedPicks.current;
      onChange(savedPicks.current);
      setFailed(true);
    } finally {
      saving.current = false;
    }
  }

  function choose(next: number[]) {
    // Kept in the menu's order, whatever order they were ticked in.
    const ordered = statuses.map((one) => one.id).filter((id) => next.includes(id));
    if (sameIds(ordered, wanted.current)) return;
    setFailed(false);
    wanted.current = ordered;
    onChange(ordered);
    void save();
  }

  const shown = statuses.filter((one) => picked.includes(one.id));
  return (
    <>
      <button
        ref={button}
        type="button"
        className="chat-fix-status tap-area"
        data-tone={shown.length === 1 ? shown[0].tone : undefined}
        aria-haspopup="menu"
        aria-expanded={anchor !== null}
        title={failed ? "Couldn't save the status" : "Statuses (only admins see these)"}
        onClick={(event) => setAnchor(anchor ? null : event.currentTarget)}
      >
        {shown.length === 0 && "Set status"}
        {shown.length === 1 && shown[0].name}
        {shown.length > 1 &&
          shown.map((one) => (
            <span key={one.id} className="chat-fix-status-name" data-tone={one.tone}>
              {one.name}
            </span>
          ))}
        <ChevronIcon size={14} />
      </button>
      {anchor && (
        <Menu
          anchor={anchor}
          label="Status"
          onClose={() => setAnchor(null)}
          choices={[
            { kind: "heading", label: "Statuses (only admins see these)" },
            ...statuses.map((one): MenuChoice => {
              const on = picked.includes(one.id);
              return {
                kind: "check",
                label: one.name,
                tone: one.tone,
                checked: on,
                onPick: () =>
                  choose(on ? picked.filter((id) => id !== one.id) : [...picked, one.id]),
              };
            }),
            { kind: "separator" },
            {
              kind: "item",
              label: "No status",
              disabled: shown.length === 0,
              onPick: () => choose([]),
            },
            { kind: "item", label: "Edit statuses…", onPick: () => setEditing(true) },
          ]}
        />
      )}
      {/* On the page's body, so the top bar's layout stays as it was behind the box. */}
      {editing &&
        createPortal(
          <StatusEditor
            statuses={statuses}
            onChanged={onStatusesChanged}
            onClose={() => {
              setEditing(false);
              button.current?.focus();
            }}
          />,
          document.body,
        )}
    </>
  );
}

/** A chat with no statuses, one list for all, so a pill's saved ticks don't reset each render. */
export const NO_STATUSES: number[] = [];

export function sameIds(one: number[], other: number[]): boolean {
  return one.length === other.length && one.every((id, i) => id === other[i]);
}

/** What changed in the statuses: how the list changes, and the id of one removed, which then
 * leaves every chat that had it. */
export type StatusesChange = {
  update: (statuses: StaffStatus[]) => StaffStatus[];
  removed?: number;
};

/** The "Edit statuses" box: rename a status, change its colour (each click moves to the next
 * one), remove it, or add one at the end. Each change saves at once. */
function StatusEditor({
  statuses,
  onChanged,
  onClose,
}: {
  statuses: StaffStatus[];
  onChanged: (change: StatusesChange) => void;
  onClose: () => void;
}) {
  const [adding, setAdding] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  /** Saves one change; false when the server refused it, whose reason then shows. */
  async function run(work: () => Promise<StatusesChange>): Promise<boolean> {
    setProblem(null);
    try {
      onChanged(await work());
      return true;
    } catch (error) {
      setProblem(error instanceof ApiError ? error.message : "Couldn't save. Try again.");
      return false;
    }
  }

  function replaced(changed: StaffStatus): StatusesChange {
    return { update: (all) => all.map((one) => (one.id === changed.id ? changed : one)) };
  }

  async function add() {
    const name = adding.trim();
    if (!name) return;
    await run(async () => {
      const made = await addStaffStatus(name);
      setAdding("");
      return { update: (all) => [...all, made] };
    });
  }

  return (
    <div className="dialog-backdrop" onMouseDown={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Edit statuses"
        className="invite-dialog status-editor"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            onClose();
          }
        }}
      >
        <div className="invite-dialog-head">
          <h2>Edit statuses</h2>
          <button type="button" className="icon-button" aria-label="Close" onClick={onClose}>
            <CloseIcon size={14} />
          </button>
        </div>
        <p className="invite-dialog-text">Only admins see these. Click a colour to change it.</p>
        <ul className="status-editor-list">
          {statuses.map((one) => (
            <StatusRow
              key={one.id}
              status={one}
              onRename={(name) =>
                run(async () => replaced(await changeStaffStatus(one.id, { name })))
              }
              onRecolour={() =>
                void run(async () =>
                  replaced(await changeStaffStatus(one.id, { tone: nextTone(one.tone) })),
                )
              }
              onRemove={() => {
                if (!window.confirm(`Remove "${one.name}"? It comes off every chat that has it.`)) {
                  return;
                }
                void run(async () => {
                  await removeStaffStatus(one.id);
                  return {
                    update: (all) => all.filter((other) => other.id !== one.id),
                    removed: one.id,
                  };
                });
              }}
            />
          ))}
        </ul>
        <form
          className="status-editor-add"
          onSubmit={(event) => {
            event.preventDefault();
            void add();
          }}
        >
          <input
            aria-label="New status"
            placeholder="New status"
            maxLength={MOST_STATUS_CHARACTERS}
            value={adding}
            onChange={(event) => setAdding(event.target.value)}
          />
          <button type="submit" className="status-editor-button" disabled={!adding.trim()}>
            Add
          </button>
        </form>
        {problem && (
          <p className="status-editor-problem" role="alert">
            {problem}
          </p>
        )}
        <div className="status-editor-foot">
          <button type="button" className="status-editor-button" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    </div>
  );
}

/** The server's longest status name. */
const MOST_STATUS_CHARACTERS = 40;

function nextTone(tone: StatusTone): StatusTone {
  return STATUS_TONES[(STATUS_TONES.indexOf(tone) + 1) % STATUS_TONES.length];
}

/** One status in the box. Its name saves on Enter or on leaving the box, when it changed; a
 * blank name goes back to the saved one. */
function StatusRow({
  status,
  onRename,
  onRecolour,
  onRemove,
}: {
  status: StaffStatus;
  /** Resolves false when the rename was refused. */
  onRename: (name: string) => Promise<boolean>;
  onRecolour: () => void;
  onRemove: () => void;
}) {
  const [name, setName] = useState(status.name);
  // A rename made elsewhere shows the new name.
  const [savedName, setSavedName] = useState(status.name);
  if (savedName !== status.name) {
    setSavedName(status.name);
    setName(status.name);
  }

  function save() {
    const typed = name.trim();
    if (!typed) setName(status.name);
    else if (typed !== status.name) {
      // A refused name goes back to the saved one, so leaving the box doesn't send it again.
      void onRename(typed).then((saved) => {
        if (!saved) setName(status.name);
      });
    }
  }

  return (
    <li className="status-editor-row">
      <button
        type="button"
        className="status-editor-swatch tap-area"
        data-tone={status.tone}
        aria-label={`Colour of ${status.name}`}
        title="Change colour"
        onClick={onRecolour}
      />
      <input
        aria-label={`Name of ${status.name}`}
        value={name}
        maxLength={MOST_STATUS_CHARACTERS}
        onChange={(event) => setName(event.target.value)}
        onBlur={save}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            save();
          }
        }}
      />
      <button
        type="button"
        className="icon-button tap-area"
        aria-label={`Remove ${status.name}`}
        title="Remove"
        onClick={onRemove}
      >
        <CloseIcon size={12} />
      </button>
    </li>
  );
}
