import {
  useCallback,
  useEffect,
  useId,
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
  listToSend,
  pickChats,
  saveDraft,
  sendDraft,
  skipDraft,
  writeDraftAgain,
  type DraftRow,
  type OwedRow,
  type PickRow,
  type ShopChat,
  type ToSendRow,
} from "./outreachApi";
import { ReplyPile } from "./ReplyPile";
import { OpenThread } from "./ShopThread";

/** How often the page asks for its rows: often while AdForge writes or sends one. */
const REFRESH_MS = 10_000;
const REFRESH_BUSY_MS = 2_000;
/** A longer message from a shop is cut here until "Show all" is pressed. */
const SAID_SHOWN = 280;

const REASONS: Record<ToSendRow["kind"], { words: string; tone: string }> = {
  pick: { words: "Pick the ads", tone: "violet" },
  video_ready: { words: "Video ready", tone: "green" },
  unclear_reply: { words: "Reply needs you", tone: "grey" },
  follow_up: { words: "No answer for 3 days", tone: "pink" },
  video_owed: { words: "Video owed", tone: "amber" },
};

export function toSendInPath(): boolean {
  return /^\/to-send\/?$/.test(window.location.pathname);
}

/** Staff only (ticket #2020): every email to a shop that waits for Send, one row each. */
export function ToSendDialog({
  onClose,
  onOpenChat,
  onSent,
}: {
  onClose: () => void;
  onOpenChat: (sessionId: string) => void;
  /** An email went out: its chats are "Already sent" now. */
  onSent: () => void;
}) {
  const [rows, setRows] = useState<ToSendRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** The drafts being changed, whose words are lost when the page closes. */
  const [editing, setEditing] = useState<Set<string>>(new Set());
  const dialog = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    dialog.current?.focus();
    return () => before?.focus();
  }, []);

  // Only the newest question's answer is shown: an older one may come later and still hold a
  // row that was just sent.
  const newest = useRef(0);
  const load = useCallback(() => {
    const mine = ++newest.current;
    return listToSend()
      .then((found) => {
        if (mine !== newest.current) return;
        setRows(found);
        setError(null);
      })
      .catch((e: unknown) => {
        if (mine === newest.current) setError(inWords(e, "Couldn't load To send."));
      });
  }, []);

  const busy = rows?.some((row) => "writing" in row && (row.writing || row.sending)) ?? false;
  useEffect(() => {
    void load();
    return () => {
      newest.current += 1;
    };
  }, [load]);
  useEffect(() => {
    const asking = window.setInterval(() => void load(), busy ? REFRESH_BUSY_MS : REFRESH_MS);
    return () => window.clearInterval(asking);
  }, [load, busy]);

  // A row's button did its work: the row is up to date, and the focus stays in the dialog
  // when the button went with it.
  const acted = useCallback(async () => {
    await load();
    window.requestAnimationFrame(() => {
      if (!dialog.current?.contains(document.activeElement)) dialog.current?.focus();
    });
  }, [load]);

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

  function close() {
    if (mayLeave()) onClose();
  }

  function openChat(sessionId: string) {
    if (!mayLeave()) return;
    onClose();
    onOpenChat(sessionId);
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
        <div className="shop-writing-body">
          <p className="invite-dialog-text">
            Only you see this. Nothing here goes out until you press Send.
          </p>
          {rows === null && !error && (
            <p className="to-send-empty" role="status">
              Getting your drafts...
            </p>
          )}
          {rows?.length === 0 && (
            <p className="to-send-empty">
              Nothing to send. A draft shows up here when you set “Ready to send” on a shop’s chat,
              when a shop’s reply needs you, or when a shop hasn’t answered for 3 days.
            </p>
          )}
          {rows && rows.length > 0 && (
            <ul className="to-send-rows" role="list">
              {rows.map((row) =>
                row.kind === "pick" ? (
                  <PickTheAds key={row.id} row={row} onActed={acted} onOpenChat={openChat} />
                ) : row.kind === "video_owed" ? (
                  <VideoOwed key={row.id} row={row} onActed={acted} />
                ) : (
                  <DraftToSend
                    key={row.id}
                    row={row}
                    onActed={acted}
                    onEditing={editingRow}
                    onSent={onSent}
                    onOpenChat={openChat}
                  />
                ),
              )}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}

function inWords(error: unknown, otherwise: string): string {
  return error instanceof ApiError ? error.message : otherwise;
}

/** One press at a time on a row, and why the last one didn't work. */
function usePress(onActed: () => Promise<void>) {
  const [busy, setBusy] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const pressing = useRef(false);
  async function press(name: string, work: () => Promise<void>): Promise<boolean> {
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
    await onActed();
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
  return (
    <li className="to-send-row" aria-labelledby={heading}>
      <div className="to-send-shop">
        <h3 id={heading}>{row.shop}</h3>
        <span className="shop-writing-mark" data-tone={reason.tone}>
          {reason.words}
        </span>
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
        {row.kind !== "video_owed" && <p>goes out on {row.goes_out_on}</p>}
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
  onEditing,
  onSent,
  onOpenChat,
}: {
  row: DraftRow;
  onActed: () => Promise<void>;
  onEditing: (id: string, on: boolean) => void;
  onSent: () => void;
  onOpenChat: (sessionId: string) => void;
}) {
  const { busy, failed, press, forget } = usePress(onActed);
  /** The words while they are changed, or null. */
  const [words, setWords] = useState<string | null>(null);
  /** The draft they started from: the row can change under them. */
  const [from, setFrom] = useState({ text: "", problem: "" });
  const box = useRef<HTMLTextAreaElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);

  const changed = words !== null && words !== from.text;
  useEffect(() => {
    onEditing(row.id, changed);
    return () => onEditing(row.id, false);
  }, [onEditing, row.id, changed]);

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
    if (await press("save", () => saveDraft(row.draft, words, from))) stopEditing();
  }

  async function send() {
    const looked =
      "This email may have gone already. Is it missing from the thread? Send it again?";
    if (row.may_have_gone && !window.confirm(looked)) return;
    if (await press("send", () => sendDraft(row.draft, row.text, row.may_have_gone))) onSent();
  }

  const sending = row.sending || busy === "send";
  const again = () => void press("write", () => writeDraftAgain(row.draft));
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
        <button
          type="button"
          className="text-button primary tap-area"
          disabled={busy !== null || row.writing}
          onClick={again}
        >
          Write it again
        </button>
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
        disabled={sending || row.writing}
        onClick={() => {
          setFrom({ text: row.text, problem: row.problem });
          setWords(row.text);
        }}
      >
        Edit
      </button>
      <button
        type="button"
        className="text-button outlined tap-area"
        disabled={busy !== null || row.sending}
        onClick={() => void press("skip", () => skipDraft(row.draft))}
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
        <div className="to-send-draft" data-writing role="status">
          <span className="spinner" aria-hidden="true" />
          Writing this email...
        </div>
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
      {said && (
        <p role="alert" className="to-send-problem">
          {said}
        </p>
      )}
    </ToSendRowFrame>
  );
}

/** A shop that was promised a video: there is no email until its ad is made. */
function VideoOwed({ row, onActed }: { row: OwedRow; onActed: () => Promise<void> }) {
  const { busy, failed, press } = usePress(onActed);
  return (
    <ToSendRowFrame
      row={row}
      onActed={onActed}
      buttons={
        <>
          {row.page && (
            <a
              className="text-button outlined tap-area"
              href={row.page.url}
              target="_blank"
              rel="noreferrer"
            >
              {row.page.words}
            </a>
          )}
          <button
            type="button"
            className="text-button outlined tap-area"
            disabled={busy !== null}
            onClick={() => void press("skip", () => skipDraft(row.draft))}
          >
            Skip
          </button>
        </>
      }
    >
      <p className="to-send-draft to-send-owed">
        No draft yet. You promised this shop a video. Make its ad, set “Ready to send”, and the
        draft appears here.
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
  onOpenChat,
}: {
  row: PickRow;
  onActed: () => Promise<void>;
  onOpenChat: (sessionId: string) => void;
}) {
  const { busy, failed, press } = usePress(onActed);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const all = row.chats.map((chat) => chat.session);
  const many = all.length > 2;
  // A chat can leave the row while it is ticked.
  const picked = all.filter((one) => ticked.has(one));

  const use = (chosen: string[]) => void press("pick", () => pickChats(row.thread, chosen, all));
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
            onClick={() => use(all)}
          >
            {many ? `Use all ${all.length}` : "Use both"}
          </button>
          {many && picked.length > 1 && (
            <button
              type="button"
              className="text-button outlined tap-area"
              disabled={busy !== null}
              onClick={() => use(picked)}
            >
              Use the ticked ones
            </button>
          )}
          <button
            type="button"
            className="text-button outlined tap-area"
            disabled={busy !== null}
            onClick={() => use([])}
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
            onOnly={() => use([chat.session])}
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
        <button type="button" className="to-send-more tap-area" onClick={onOpen}>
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
