import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { ApiError } from "./api";
import { fullTime } from "./activityParts";
import { CloseIcon, PlayIcon } from "./icons";
import { usePreloadWhenNear } from "./nearScreen";
import {
  addNote,
  decideWrongLink,
  listToSend,
  pickChats,
  removeNote,
  saveDraft,
  sendDraft,
  skipDraft,
  unskipDraft,
  unskipPick,
  writeDraftAgain,
  type ByItselfRow,
  type DraftRow,
  type OwedPage,
  type OwedRow,
  type PickRow,
  type ShopChat,
  type ShopNote,
  type ToSendList,
  type ToSendRow,
  type WrongLink,
} from "./outreachApi";
import { NoteBox } from "./NoteBox";
import { ReplyPile } from "./ReplyPile";
import { sessionTitle } from "./sessionTitle";
import { OpenThread } from "./ShopThread";
import { useAskBeforeUnload } from "./useAskBeforeUnload";

/** How often the page asks for its rows: often while AdForge writes or sends one. */
const REFRESH_MS = 10_000;
const REFRESH_BUSY_MS = 2_000;
const GIVES_UP_AFTER_MS = 30_000;
/** A longer message from a shop is cut here until "Show all" is pressed. */
const SAID_SHOWN = 280;

const REASONS: Record<ToSendRow["kind"], { words: string; tone: string }> = {
  pick: { words: "Pick the ads", tone: "violet" },
  video_ready: { words: "Video ready", tone: "green" },
  unclear_reply: { words: "Reply needs you", tone: "grey" },
  follow_up: { words: "No answer for 3 days", tone: "pink" },
  asked_for: { words: "An email you asked for", tone: "teal" },
  video_owed: { words: "Video owed", tone: "amber" },
  no_page: { words: "No product page found", tone: "amber" },
  needs_you: { words: "Its ad needs you", tone: "amber" },
  being_made: { words: "Its ad is being made", tone: "blue" },
};

/* By kind: the server gives every draft's row the same fields. */
function isOwed(row: ToSendRow): row is OwedRow {
  return row.kind === "video_owed" || row.kind === "no_page";
}

function isMadeByItself(row: ToSendRow): row is ByItselfRow {
  return row.kind === "being_made" || row.kind === "needs_you";
}

export function toSendInPath(): boolean {
  return /^\/to-send\/?$/.test(window.location.pathname);
}

/** The page as it was closed, for the next time it opens in this tab: how far down it was, and
 * its rows, which show until the list comes again. */
export type ToSendKept = { top: number; rows: ToSendRow[] | null; wrongLinks: WrongLink[] };

/** Staff only (ticket #2020): every email to a shop that waits for Send, one row each. */
export function ToSendDialog({
  notRead = [],
  kept = null,
  onClose,
  onConnections,
  onOpenChat,
  onSent,
  onStartAd,
  onUseForEvery,
}: {
  /** A sentence for each mailbox whose replies don't come in. */
  notRead?: string[];
  /** What `onClose` gave the last time, or null the first time. */
  kept?: ToSendKept | null;
  onClose: (kept: ToSendKept) => void;
  onConnections: () => void;
  onOpenChat: (sessionId: string) => void;
  /** An email went out: its chats are "Already sent" now. */
  onSent: () => void;
  /** A new chat for a shop's product page, its address typed in but not sent. */
  onStartAd: (page: OwedPage, thread: number) => void;
  /** Makes a note about one shop a rule for every email of that kind. */
  onUseForEvery: (kind: DraftRow["kind"], text: string) => void;
}) {
  const [rows, setRows] = useState<ToSendRow[] | null>(kept?.rows?.length ? kept.rows : null);
  /** The list came since the page opened. Until then the rows are the ones it was closed with. */
  const [fresh, setFresh] = useState(false);
  const [wrongLinks, setWrongLinks] = useState<WrongLink[]>(kept?.wrongLinks ?? []);
  const [error, setError] = useState<string | null>(null);
  /** The drafts being changed, whose words are lost when the page closes. */
  const [editing, setEditing] = useState<Set<string>>(new Set());
  /** The last Skip, and the rows that were above it: its line stands where the row was. */
  const [skipped, setSkipped] = useState<(Skipped & { above: string[] }) | null>(null);
  const dialog = useRef<HTMLDivElement>(null);
  const body = useRef<HTMLDivElement>(null);
  useAskBeforeUnload(editing.size > 0);

  const [startsAt] = useState(kept?.top ?? 0);
  useLayoutEffect(() => {
    if (body.current) body.current.scrollTop = startsAt;
  }, [startsAt]);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    dialog.current?.focus();
    return () => before?.focus();
  }, []);

  const [list] = useState(() =>
    oneAtATime(
      (found) => {
        setRows(found.rows);
        setFresh(true);
        setWrongLinks(found.wrongLinks);
        setError(null);
      },
      (e) => setError(inWords(e, "Couldn't load To send.")),
    ),
  );
  const load = list.ask;

  const busy = rows?.some((row) => "writing" in row && (row.writing || row.sending)) ?? false;
  useEffect(() => {
    list.open();
    void list.ask();
    return list.close;
  }, [list]);
  useEffect(() => {
    const asked = window.setInterval(list.askIfIdle, busy ? REFRESH_BUSY_MS : REFRESH_MS);
    return () => window.clearInterval(asked);
  }, [list, busy]);

  /** His words show the moment they are saved; the list's next answer confirms them. */
  const saved = useCallback((id: string, text: string, basis?: string) => {
    setRows(
      (now) =>
        now?.map((row) =>
          row.id === id && "writing" in row
            ? {
                ...row,
                text,
                edited: true,
                basis,
                may_edit: true,
                writing: false,
                problem: "",
                old_words: [],
              }
            : row,
        ) ?? null,
    );
  }, []);

  // How many drafts AdForge is writing, and the most it was since they began.
  const beingWritten = rows?.filter((row) => "writing" in row && row.writing).length ?? 0;
  const [mostWritten, setMostWritten] = useState(0);
  const most = beingWritten ? Math.max(mostWritten, beingWritten) : 0;
  if (most !== mostWritten) setMostWritten(most);

  /** The focus stays in the dialog when a pressed button went with its row. */
  const keepFocus = useCallback(() => {
    window.requestAnimationFrame(() => {
      if (!dialog.current?.contains(document.activeElement)) dialog.current?.focus();
    });
  }, []);

  // A row's button did its work: the row is up to date.
  const acted = useCallback(async () => {
    await load();
    keepFocus();
  }, [load, keepFocus]);

  /** The row gives way to its line at once; the list's next answer confirms it. */
  function rowSkipped(gone: Skipped) {
    const ids = rows?.map((row) => row.id) ?? [];
    setSkipped({ ...gone, above: ids.slice(0, Math.max(0, ids.indexOf(gone.row))) });
    setRows((now) => now?.filter((row) => row.id !== gone.row) ?? null);
    keepFocus();
  }

  const editingRow = useCallback((id: string, on: boolean) => {
    setEditing((now) => {
      const next = new Set(now);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);

  function mayLeave() {
    return editing.size === 0 || window.confirm("Close without saving your changes?");
  }

  const closeAsItIs = () => onClose({ top: body.current?.scrollTop ?? 0, rows, wrongLinks });

  function close() {
    if (mayLeave()) closeAsItIs();
  }

  /** Closes the page, once he agreed to lose changed words, and goes on. */
  function leaveFor(next: () => void) {
    if (!mayLeave()) return;
    closeAsItIs();
    next();
  }
  const openChat = (sessionId: string) => leaveFor(() => onOpenChat(sessionId));

  const lines = (rows ?? []).map((row) =>
    row.kind === "pick" ? (
      <PickTheAds
        key={row.id}
        row={row}
        onActed={acted}
        fresh={fresh}
        onSkipped={rowSkipped}
        onOpenChat={openChat}
      />
    ) : isOwed(row) ? (
      <VideoOwed
        key={row.id}
        row={row}
        onActed={acted}
        fresh={fresh}
        onSkipped={rowSkipped}
        onStartAd={(page) => leaveFor(() => onStartAd(page, row.thread))}
        onOpenChat={openChat}
      />
    ) : isMadeByItself(row) ? (
      <MadeByItself key={row.id} row={row} onActed={acted} onOpenChat={openChat} />
    ) : (
      <DraftToSend
        key={row.id}
        row={row}
        onActed={acted}
        fresh={fresh}
        onSkipped={rowSkipped}
        onEditing={editingRow}
        onSaved={saved}
        onSent={onSent}
        onOpenChat={openChat}
        onUseForEvery={(text) => leaveFor(() => onUseForEvery(row.kind, text))}
      />
    ),
  );
  if (skipped) {
    const line = (
      <li key={`skipped ${skipped.key}`} className="to-send-skipped">
        <SkippedLine
          skipped={skipped}
          onUndone={async () => {
            await acted();
            // Another row can be skipped meanwhile: its line stays.
            setSkipped((now) => (now?.key === skipped.key ? null : now));
          }}
        />
      </li>
    );
    lines.splice(placeUnder(skipped.above, rows ?? []), 0, line);
  }

  return (
    <div className="dialog-backdrop" onMouseDown={close}>
      <div
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-label="To send"
        tabIndex={-1}
        className="invite-dialog shop-writing"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            close();
          }
        }}
      >
        <div className="invite-dialog-head shop-writing-head">
          <h2>To send</h2>
          <button type="button" className="icon-button tap-area" aria-label="Close" onClick={close}>
            <CloseIcon size={14} />
          </button>
        </div>
        {error && (
          <p role="alert" className="shop-writing-said" data-error>
            {error}
          </p>
        )}
        <div ref={body} className="shop-writing-body">
          <p className="invite-dialog-text">
            Only you see this. Nothing here goes out until you press Send.
          </p>
          {wrongLinks.map((one) => (
            <WrongLinkLine key={one.id} wrong={one} onActed={acted} />
          ))}
          {notRead.map((sentence) => (
            <div key={sentence} className="notice needs-you to-send-notice" role="status">
              <span>{sentence}</span>
              <button
                type="button"
                className="to-send-more tap-area"
                onClick={() => leaveFor(onConnections)}
              >
                Open Connections
              </button>
            </div>
          ))}
          {beingWritten > 0 && (
            <p className="to-send-said" role="status">
              {writingWords(most, beingWritten)}
            </p>
          )}
          {rows === null && !error && (
            <p className="to-send-empty" role="status">
              Getting your drafts...
            </p>
          )}
          {rows?.length === 0 && (
            <p className="to-send-empty">
              Nothing to send. A draft shows up here when you set “Ready to send” on a shop’s chat,
              when a shop’s reply needs you, when a shop hasn’t answered for 3 days, or when you ask
              for an email on the Shops page.
            </p>
          )}
          {lines.length > 0 && (
            <ul className="to-send-rows" role="list">
              {lines}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}

/** One shop's link went to another in staff's email. Each button does one thing, and nothing
 * happens before a press. */
function WrongLinkLine({ wrong, onActed }: { wrong: WrongLink; onActed: () => Promise<void> }) {
  const { busy, failed, press } = usePress(onActed);
  const button = (what: Parameters<typeof decideWrongLink>[1], words: string) => (
    <button
      type="button"
      className="text-button outlined tap-area"
      disabled={busy !== null}
      onClick={() => void press(what, () => decideWrongLink(wrong.id, what))}
    >
      {words}
    </button>
  );
  return (
    <div className="to-send-wrong" role="group" aria-label={wrong.words}>
      <p className="to-send-problem">
        {wrong.words} Sent{" "}
        <time dateTime={wrong.at} title={fullTime(wrong.at)}>
          {onDay(wrong.at)}
        </time>
        .{wrong.locked && " The link is locked: it asks for the shop's email before it opens."}
      </p>
      <div className="to-send-wrong-buttons">
        {wrong.can_lock &&
          (wrong.locked ? button("unlock", "Unlock") : button("lock", "Lock this link"))}
        {button("write", "Write the right-link email")}
        {button("dismiss", "Dismiss")}
        <OpenThread shop={wrong.shop} url={wrong.open_url} />
      </div>
      {failed && (
        <p role="alert" className="to-send-said">
          {failed}
        </p>
      )}
    </div>
  );
}

/** Asks for the list one question at a time, and shows every answer: a list that answers slower
 * than the page asks must never leave the page on old rows (it froze that way on Dec 30 2026,
 * when only the newest question's answer was shown). Only an answer that a press overtook is
 * dropped, as it may still hold a row that was just sent; one more question follows it. */
function oneAtATime(show: (found: ToSendList) => void, failed: (error: unknown) => void) {
  let underWay: { done: Promise<void>; dropped: boolean } | null = null;
  let following: Promise<void> | null = null;
  let closed = false;

  /** The list as it is after this moment: for a press, and for opening the page. */
  function ask(): Promise<void> {
    if (underWay) {
      underWay.dropped = true;
      following ??= underWay.done.then(() => {
        following = null;
        return ask();
      });
      return following;
    }
    const mine = { done: Promise.resolve(), dropped: false };
    // One whose answer never comes, as when the connection dropped, holds up nothing for long.
    const stop = new AbortController();
    const tooLong = window.setTimeout(() => stop.abort(), GIVES_UP_AFTER_MS);
    mine.done = listToSend(stop.signal)
      .then((found) => {
        if (!mine.dropped && !closed) show(found);
      })
      .catch((e: unknown) => {
        if (!mine.dropped && !closed) failed(e);
      })
      .finally(() => {
        window.clearTimeout(tooLong);
        underWay = null;
      });
    underWay = mine;
    return mine.done;
  }

  return {
    ask,
    /** The page's own asking, every few seconds: an answer on its way comes first. */
    askIfIdle: () => {
      if (!underWay) void ask();
    },
    open: () => {
      closed = false;
    },
    close: () => {
      closed = true;
    },
  };
}

/** "Writing 22 drafts, 9 done. This page updates by itself." */
function writingWords(most: number, left: number): string {
  const drafts = most === 1 ? "1 draft" : `${most} drafts`;
  const done = most > left ? `, ${most - left} done` : "";
  return `Writing ${drafts}${done}. This page updates by itself.`;
}

function inWords(error: unknown, otherwise: string): string {
  return error instanceof ApiError ? error.message : otherwise;
}

/** The place in the list right under the nearest of the rows `above` that is still there. */
function placeUnder(above: string[], rows: ToSendRow[]): number {
  const ids = rows.map((row) => row.id);
  const nearest = [...above].reverse().find((id) => ids.includes(id));
  return nearest === undefined ? 0 : ids.indexOf(nearest) + 1;
}

/** What the last Skip took off the page, and its way back. `key` tells two Skips apart. */
type Skipped = { key: string; row: string; words: string; undo: () => Promise<void> };

function skippedDraft(row: DraftRow | OwedRow): Skipped {
  const what = isOwed(row) ? "the video owed" : "the email";
  return {
    key: `${row.id} ${Date.now()}`,
    row: row.id,
    words: `Skipped ${what} to ${row.shop}.`,
    undo: () => unskipDraft(row.draft),
  };
}

function SkippedLine({ skipped, onUndone }: { skipped: Skipped; onUndone: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  async function undo() {
    setBusy(true);
    setFailed(null);
    try {
      await skipped.undo();
    } catch (e) {
      setFailed(inWords(e, "That didn't work. Try again."));
      setBusy(false);
      return;
    }
    await onUndone();
  }
  return (
    <div className="notice to-send-notice" role="status">
      <span>{failed ?? skipped.words}</span>
      <button
        type="button"
        className="to-send-more tap-area"
        disabled={busy}
        onClick={() => void undo()}
      >
        Undo
      </button>
    </div>
  );
}

/** The words as the server keeps them (outreach/drafts.py:edit). */
function asSaved(words: string): string {
  return words.replace(/\r\n/g, "\n").replace(/\0/g, "").trim();
}

/** One press at a time on a row, and why the last one didn't work. */
function usePress(onActed: () => Promise<void>) {
  const [busy, setBusy] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const pressing = useRef(false);
  /** `free`: the row can be pressed again before the whole list came again. */
  async function press(name: string, work: () => Promise<void>, free = false): Promise<boolean> {
    if (pressing.current) return false;
    pressing.current = true;
    setBusy(name);
    setFailed(null);
    let worked = true;
    try {
      await work();
    } catch (e) {
      worked = false;
      setFailed(inWords(e, "That didn't work. Try again."));
    }
    const listed = onActed();
    if (!free) await listed;
    pressing.current = false;
    setBusy(null);
    return worked;
  }
  return { busy, failed, press, forget: () => setFailed(null) };
}

/** What every row has: whose it is and why it is here, what the shop said, and its buttons. */
function ToSendRowFrame({
  row,
  onActed,
  under,
  buttons,
  children,
}: {
  row: ToSendRow;
  onActed: () => Promise<void>;
  /** Under the shop's name. */
  under?: ReactNode;
  buttons: ReactNode;
  children: ReactNode;
}) {
  const heading = useId();
  const reason = REASONS[row.kind];
  const waited = "waited" in row ? row.waited : null;
  return (
    <li className="to-send-row" aria-labelledby={heading}>
      <div className="to-send-shop">
        <h3 id={heading}>{row.shop}</h3>
        <span className="shop-writing-mark" data-tone={reason.tone}>
          {reason.words}
        </span>
        {waited && (
          <span className="shop-writing-mark" data-tone="grey">
            Waited {waited}
          </span>
        )}
        <OpenThread shop={row.shop} url={row.open_url} />
        {under}
      </div>
      <div className="to-send-email">
        {row.known ? (
          <p className="to-send-said">
            {row.known.words} <strong>{row.known.end}</strong>
          </p>
        ) : (
          row.said && <TheySaid said={row.said} />
        )}
        {row.said && row.kind === "unclear_reply" && (
          <ReplyPile
            shop={row.shop}
            reply={row.said}
            neverWrite={false}
            onMoved={() => void onActed()}
          />
        )}
        {children}
      </div>
      <div className="to-send-buttons">
        {buttons}
        {!isOwed(row) && !isMadeByItself(row) && <p>goes out on {row.goes_out_on}</p>}
      </div>
    </li>
  );
}

function TheySaid({ said }: { said: NonNullable<ToSendRow["said"]> }) {
  const [all, setAll] = useState(false);
  const long = said.text.length > SAID_SHOWN;
  const shown = long && !all ? `${said.text.slice(0, SAID_SHOWN).trimEnd()}…` : said.text;
  return (
    <p className="to-send-said">
      They said,{" "}
      <time dateTime={said.at} title={fullTime(said.at)}>
        {onDay(said.at)}
      </time>
      : <strong>“{shown}”</strong>
      {long && (
        <button type="button" className="to-send-more tap-area" onClick={() => setAll(!all)}>
          {all ? "Show less" : "Show all"}
        </button>
      )}
    </p>
  );
}

/** "today 10:40 AM", or "Dec 20". */
export function onDay(at: string, now: Date = new Date()): string {
  const date = new Date(at);
  if (date.toDateString() === now.toDateString()) return `today ${timeOf(date)}`;
  return date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

/** "Dec 20, 3:40 PM". */
function dayAndTime(at: string): string {
  const date = new Date(at);
  const day = date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  return `${day}, ${timeOf(date)}`;
}

function timeOf(date: Date): string {
  const time = date.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  return time.replace(/[\u202f\u00a0]/g, " ");
}

function DraftToSend({
  row,
  onActed,
  fresh,
  onSkipped,
  onEditing,
  onSaved,
  onSent,
  onOpenChat,
  onUseForEvery,
}: {
  row: DraftRow;
  onActed: () => Promise<void>;
  /** Whether the row is as the server has it now. An old one can't be skipped, nor its ad started:
   * the shop may have written since, or its ad been started. The server refuses an old Send. */
  fresh: boolean;
  onSkipped: (skipped: Skipped) => void;
  onEditing: (id: string, on: boolean) => void;
  /** His words for this row are saved. */
  onSaved: (id: string, text: string, basis?: string) => void;
  onSent: () => void;
  onOpenChat: (sessionId: string) => void;
  onUseForEvery: (text: string) => void;
}) {
  const { busy, failed, press, forget } = usePress(onActed);
  /** The words while they are changed, or null. */
  const [words, setWords] = useState<string | null>(null);
  /** The draft they started from: the row can change under them. */
  const [from, setFrom] = useState<{ text: string; problem: string; basis?: string }>({
    text: "",
    problem: "",
  });
  const box = useRef<HTMLTextAreaElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);

  const changed = words !== null && words !== from.text;
  useEffect(() => {
    onEditing(row.id, changed);
    return () => onEditing(row.id, false);
  }, [onEditing, row.id, changed]);

  // A typed note is lost with the page too.
  const noteTyped = useCallback(
    (typed: boolean) => onEditing(`${row.id} note`, typed),
    [onEditing, row.id],
  );
  useEffect(() => () => noteTyped(false), [noteTyped]);

  const editing = words !== null;
  useEffect(() => {
    if (editing) box.current?.focus();
  }, [editing]);

  function stopEditing() {
    setWords(null);
    forget();
    window.requestAnimationFrame(() => editButton.current?.focus());
  }

  async function save() {
    if (words === null) return;
    // The row shows his words as soon as they are saved, not once the whole list came again.
    const work = async () => {
      const basis = await saveDraft(row.draft, words, from);
      onSaved(row.id, asSaved(words), basis);
      stopEditing();
    };
    await press("save", work, true);
  }

  async function send() {
    const looked =
      "This email may have gone already. Is it missing from the thread? Send it again?";
    if (row.may_have_gone && !window.confirm(looked)) return;
    if (await press("send", () => sendDraft(row.draft, row.text, row.may_have_gone))) onSent();
  }

  async function skip() {
    await press("skip", async () => {
      await skipDraft(row.draft);
      onSkipped(skippedDraft(row));
    });
  }

  const sending = row.sending || busy === "send";
  const mayWriteOver = () => !row.edited || window.confirm("Write over your changes?");

  function again() {
    if (mayWriteOver()) void press("write", () => writeDraftAgain(row.draft));
  }

  function remove(note: ShopNote) {
    if (mayWriteOver()) void press("note", () => removeNote(row.draft, note.id));
  }

  const writeAgain = (look: "primary" | "outlined") => (
    <button
      type="button"
      className={`text-button ${look} tap-area`}
      disabled={busy !== null || row.writing || row.sending}
      onClick={again}
    >
      Write again
    </button>
  );
  const said = failed ?? (row.send_problem || null);
  const buttons = editing ? (
    <>
      <button
        type="button"
        className="text-button primary tap-area"
        disabled={busy !== null || words.trim() === ""}
        onClick={() => void save()}
      >
        {busy === "save" ? "Saving..." : "Save"}
      </button>
      <button type="button" className="text-button outlined tap-area" onClick={stopEditing}>
        Cancel
      </button>
    </>
  ) : (
    <>
      {row.problem ? (
        writeAgain("primary")
      ) : (
        <button
          type="button"
          className={`text-button ${row.may_have_gone ? "outlined" : "primary"} tap-area`}
          disabled={busy !== null || row.writing || row.sending || row.being_changed !== ""}
          onClick={() => void send()}
        >
          {sending ? "Sending..." : row.may_have_gone ? "Send again" : "Send"}
        </button>
      )}
      <button
        ref={editButton}
        type="button"
        className="text-button outlined tap-area"
        // Also while it waits to be written again: his words win. Not before it has any.
        disabled={busy !== null || sending || (row.writing && !row.text) || row.may_edit === false}
        onClick={() => {
          setFrom({ text: row.text, problem: row.problem, basis: row.basis });
          setWords(row.text);
        }}
      >
        Edit
      </button>
      {!row.problem && writeAgain("outlined")}
      <button
        type="button"
        className="text-button outlined tap-area"
        disabled={!fresh || busy !== null || row.sending}
        onClick={() => void skip()}
      >
        Skip
      </button>
    </>
  );
  return (
    <ToSendRowFrame
      row={row}
      onActed={onActed}
      buttons={buttons}
      under={row.chats.map((chat) => (
        <div key={chat.session} className="to-send-chat">
          <button
            type="button"
            className="to-send-more tap-area"
            title={sessionTitle(chat, { staff: true })}
            onClick={() => onOpenChat(chat.session)}
          >
            Open the chat
          </button>
          {chat.videos.map((one) => (
            <span key={one.video}>
              {chat.videos.length > 1 ? `Ad ${one.number} finished` : "Finished"}{" "}
              {dayAndTime(one.finished_at)}
            </span>
          ))}
        </div>
      ))}
    >
      {row.writing && !editing ? (
        <>
          <div className="to-send-draft" data-writing role="status">
            <span className="spinner" aria-hidden="true" />
            {row.text && row.may_edit !== false
              ? "Writing this email again. Edit it now and your words stay."
              : "Writing this email..."}
          </div>
          {/* The words it has until then: he reads them, and Edit starts from them. */}
          {row.text && row.may_edit !== false && (
            <div className="to-send-draft">{withLinks(row.text)}</div>
          )}
        </>
      ) : editing ? (
        <div className="shop-words to-send-words">
          <div className="shop-words-shown" aria-hidden="true">
            {words}
            {"\n"}
          </div>
          <textarea
            ref={box}
            aria-label={`Email to ${row.shop}`}
            value={words}
            onChange={(event) => setWords(event.target.value)}
            onKeyDown={(event) => {
              // Escape leaves the words, not the page; changed words are asked about.
              if (event.key !== "Escape") return;
              event.preventDefault();
              event.stopPropagation();
              if (!changed || window.confirm("Drop your changes?")) stopEditing();
            }}
          />
        </div>
      ) : (
        row.text && <div className="to-send-draft">{withLinks(row.text)}</div>
      )}
      {!row.writing && row.being_changed && (
        <p role="status" className="to-send-said">
          {row.being_changed}
        </p>
      )}
      {!editing && !row.writing && row.problem && <p className="to-send-problem">{row.problem}</p>}
      {!row.writing &&
        row.old_words.map((line) => (
          <p key={line} className="to-send-said">
            {line}
          </p>
        ))}
      {said && (
        <p role="alert" className="to-send-problem">
          {said}
        </p>
      )}
      {row.notes.length > 0 && (
        <ul className="to-send-notes" role="list" aria-label={`Your notes about ${row.shop}`}>
          {row.notes.map((note) => (
            <Note
              key={note.id}
              note={note}
              disabled={busy !== null || row.sending || editing}
              onUseForEvery={() => onUseForEvery(note.text)}
              onRemove={() => remove(note)}
            />
          ))}
        </ul>
      )}
      {/* His open changes would be written over. */}
      {!editing && (
        <NoteBox
          label={`Tell AdForge about ${row.shop}`}
          hint="Tell AdForge what to change, or what to know about this shop…"
          button="Tell AdForge"
          disabled={busy !== null || row.sending}
          onTyped={noteTyped}
          onSend={(text) => press("note", () => addNote(row.draft, text))}
        />
      )}
    </ToSendRowFrame>
  );
}

/** What staff told AdForge about the shop: for this email, or greyed for an earlier one. */
function Note({
  note,
  disabled,
  onUseForEvery,
  onRemove,
}: {
  note: ShopNote;
  disabled: boolean;
  onUseForEvery: () => void;
  onRemove: () => void;
}) {
  return (
    <li className="to-send-note" data-older={note.older || undefined}>
      <p>
        {note.older ? (
          <>
            Told AdForge{" "}
            <time dateTime={note.at} title={fullTime(note.at)}>
              {onDay(note.at)}
            </time>
            :{" "}
          </>
        ) : (
          "You told AdForge: "
        )}
        <span>{note.text}</span>
      </p>
      <button type="button" className="to-send-more tap-area" onClick={onUseForEvery}>
        Use for every shop
      </button>
      <button
        type="button"
        className="to-send-more tap-area"
        disabled={disabled}
        onClick={onRemove}
      >
        Remove
      </button>
    </li>
  );
}

/** An ad AdForge makes by itself: there is no email until it is finished. */
function MadeByItself({
  row,
  onActed,
  onOpenChat,
}: {
  row: ByItselfRow;
  onActed: () => Promise<void>;
  onOpenChat: (sessionId: string) => void;
}) {
  const needsYou = row.kind === "needs_you";
  return (
    <ToSendRowFrame
      row={row}
      onActed={onActed}
      buttons={row.chats.map((chat) => (
        <button
          key={chat.session}
          type="button"
          className={`text-button ${needsYou ? "primary" : "outlined"} tap-area`}
          onClick={() => onOpenChat(chat.session)}
        >
          Open its chat
        </button>
      ))}
    >
      <p className="to-send-draft to-send-owed">
        {needsYou ? `${row.reason} ` : ""}The draft appears here when the ad is finished.
      </p>
    </ToSendRowFrame>
  );
}

/** A shop that was promised a video, or whose product wasn't found to make its ad by itself:
 * there is no email until its ad is made. */
function VideoOwed({
  row,
  onActed,
  fresh,
  onSkipped,
  onStartAd,
  onOpenChat,
}: {
  row: OwedRow;
  onActed: () => Promise<void>;
  fresh: boolean;
  onSkipped: (skipped: Skipped) => void;
  onStartAd: (page: OwedPage) => void;
  onOpenChat: (sessionId: string) => void;
}) {
  const { busy, failed, press } = usePress(onActed);
  const { page } = row;
  const begun = row.chats[0];

  async function skip() {
    await press("skip", async () => {
      await skipDraft(row.draft);
      onSkipped(skippedDraft(row));
    });
  }

  return (
    <ToSendRowFrame
      row={row}
      onActed={onActed}
      buttons={
        <>
          {begun && (
            <button
              type="button"
              className="text-button primary tap-area"
              onClick={() => onOpenChat(begun.session)}
            >
              Open its chat
            </button>
          )}
          {page && (
            <>
              {!begun && (
                <button
                  type="button"
                  className="text-button primary tap-area"
                  disabled={!fresh}
                  onClick={() => onStartAd(page)}
                >
                  Start its ad
                </button>
              )}
              <a
                className="text-button outlined tap-area"
                href={page.url}
                target="_blank"
                rel="noreferrer"
              >
                {page.words}
              </a>
            </>
          )}
          <button
            type="button"
            className="text-button outlined tap-area"
            disabled={!fresh || busy !== null}
            onClick={() => void skip()}
          >
            Skip
          </button>
        </>
      }
    >
      <p className="to-send-draft to-send-owed">
        {begun
          ? "Its ad is being made. Set its chat to “Ready to send” when it's good, and the draft appears here."
          : row.kind === "no_page"
            ? "AdForge couldn't find its product's page, so it made no ad. Make its ad, set “Ready to send”, and the draft appears here."
            : "No draft yet. You promised this shop a video. Make its ad, set “Ready to send”, and the draft appears here."}
      </p>
      {failed && (
        <p role="alert" className="to-send-problem">
          {failed}
        </p>
      )}
    </ToSendRowFrame>
  );
}

/** The links stand out, so a wrong one is seen. They open nothing: opening a shop's own link
 * would count as the shop. */
function withLinks(text: string): ReactNode[] {
  return text.split(/(https?:\/\/\S+)/).map((part, i) =>
    i % 2 === 0 ? (
      part
    ) : (
      <span key={i} className="to-send-link">
        {part}
      </span>
    ),
  );
}

/** A shop with several chats ready: one press says whose videos go in its email. */
function PickTheAds({
  row,
  onActed,
  fresh,
  onSkipped,
  onOpenChat,
}: {
  row: PickRow;
  onActed: () => Promise<void>;
  fresh: boolean;
  onSkipped: (skipped: Skipped) => void;
  onOpenChat: (sessionId: string) => void;
}) {
  const { busy, failed, press } = usePress(onActed);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const all = row.chats.map((chat) => chat.session);
  const many = all.length > 2;
  // A chat can leave the row while it is ticked.
  const picked = all.filter((one) => ticked.has(one));

  const choose = (chosen: string[]) => press("pick", () => pickChats(row.thread, chosen, all));
  async function skip() {
    await press("pick", async () => {
      await pickChats(row.thread, [], all);
      onSkipped({
        key: `${row.id} ${Date.now()}`,
        row: row.id,
        words: `Skipped the email to ${row.shop}.`,
        undo: () => unskipPick(row.thread, all),
      });
    });
  }
  const playingRef = useRef<HTMLVideoElement>(null);

  return (
    <ToSendRowFrame
      row={row}
      onActed={onActed}
      buttons={
        <>
          <button
            type="button"
            className="text-button primary tap-area"
            disabled={busy !== null}
            onClick={() => void choose(all)}
          >
            {many ? `Use all ${all.length}` : "Use both"}
          </button>
          {many && picked.length > 1 && (
            <button
              type="button"
              className="text-button outlined tap-area"
              disabled={busy !== null}
              onClick={() => void choose(picked)}
            >
              Use the ticked ones
            </button>
          )}
          <button
            type="button"
            className="text-button outlined tap-area"
            disabled={!fresh || busy !== null}
            onClick={() => void skip()}
          >
            Skip
          </button>
        </>
      }
    >
      <p className="to-send-ask">
        {row.shop} has {all.length} chats marked Ready to send. Which ads go in the email?
      </p>
      <ul className="to-send-cards" role="list">
        {row.chats.map((chat) => (
          <ChatCard
            key={chat.session}
            chat={chat}
            playingRef={playingRef}
            tick={
              many
                ? {
                    on: ticked.has(chat.session),
                    flip: () =>
                      setTicked((now) => {
                        const next = new Set(now);
                        if (!next.delete(chat.session)) next.add(chat.session);
                        return next;
                      }),
                  }
                : null
            }
            busy={busy !== null}
            onOnly={() => void choose([chat.session])}
            onOpen={() => onOpenChat(chat.session)}
          />
        ))}
      </ul>
      {failed && (
        <p role="alert" className="to-send-problem">
          {failed}
        </p>
      )}
    </ToSendRowFrame>
  );
}

function ChatCard({
  chat,
  playingRef,
  tick,
  busy,
  onOnly,
  onOpen,
}: {
  chat: ShopChat;
  playingRef: RefObject<HTMLVideoElement | null>;
  tick: { on: boolean; flip: () => void } | null;
  busy: boolean;
  onOnly: () => void;
  onOpen: () => void;
}) {
  const made = dayAndTime(chat.made_at);
  return (
    <li className="to-send-card" data-on={tick?.on || undefined}>
      <div className="to-send-card-head">
        {tick ? (
          <label className="tap-area">
            <input
              type="checkbox"
              checked={tick.on}
              onChange={tick.flip}
              aria-label={`Tick the chat made ${made}`}
            />
            Made {made}
          </label>
        ) : (
          <span>Made {made}</span>
        )}
        <button
          type="button"
          className="to-send-more tap-area"
          title={sessionTitle(chat, { staff: true })}
          onClick={onOpen}
        >
          Open the chat
        </button>
      </div>
      <div className="to-send-videos">
        {chat.videos.map((one) => (
          <SmallVideo
            key={one.video}
            src={one.video}
            name={`Ad ${one.number}`}
            playingRef={playingRef}
          />
        ))}
      </div>
      <button
        type="button"
        className="text-button outlined tap-area"
        disabled={busy}
        aria-label={`Only this one, made ${made}`}
        onClick={onOnly}
      >
        Only this one
      </button>
    </li>
  );
}

/** A finished ad as a picture that plays when pressed. One plays at a time. */
function SmallVideo({
  src,
  name,
  playingRef,
}: {
  src: string;
  name: string;
  playingRef: RefObject<HTMLVideoElement | null>;
}) {
  const video = useRef<HTMLVideoElement>(null);
  const preload = usePreloadWhenNear(video);
  const [started, setStarted] = useState(false);

  function play() {
    const player = video.current;
    if (!player) return;
    setStarted(true);
    player.currentTime = 0;
    player.focus();
    // A browser that refuses still shows its own play button.
    void player.play()?.catch(() => {});
  }

  return (
    <div className="to-send-video">
      <video
        ref={video}
        src={`${src}#t=0.1`}
        preload={preload}
        playsInline
        controls={started}
        tabIndex={started ? 0 : -1}
        aria-label={name}
        onPlay={(event) => {
          const before = playingRef.current;
          if (before && before !== event.currentTarget) before.pause();
          playingRef.current = event.currentTarget;
        }}
      />
      {!started && (
        <button type="button" aria-label={`Play ${name}`} onClick={play}>
          <span className="to-send-play" aria-hidden="true">
            <PlayIcon size={12} />
          </span>
          <span className="to-send-video-name" aria-hidden="true">
            {name}
          </span>
        </button>
      )}
    </div>
  );
}
