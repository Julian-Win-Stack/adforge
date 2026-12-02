import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import type { Message, PassageReply } from "./api";
import { cleanWords } from "./agentText";
import { ChatIcon } from "./icons";

export const MAX_PASSAGES = 10;
const MAX_PASSAGE_LENGTH = 2000;
const EDGE = 8;
const GAP = 8;

/** One reply the owner is writing: the agent's words it picks, kept as where they start and
 * end in one text of one message, so the marks stay on them whatever the chat draws. */
export type Reply = {
  id: number;
  message: number;
  /** The stored text the words were picked from: the message's, or one text of its card. */
  source: string;
  /** Which text of its card, when the card has several: the same words can be in two. */
  place: string;
  start: number;
  end: number;
  note: string;
};

type Picked = Omit<Reply, "id" | "note">;
type Popup =
  | { kind: "new"; pick: Picked; at: DOMRect; back: HTMLElement | null }
  | { kind: "change"; id: number; at: DOMRect; back: HTMLElement | null };

type Replies = {
  replies: Reply[];
  popup: Popup | null;
  openNew: (pick: Picked, at: DOMRect) => void;
  openChange: (id: number, at: DOMRect) => void;
  close: () => void;
  add: (pick: Picked, note: string) => void;
  save: (id: number, note: string) => void;
  remove: (id: number) => void;
  clear: () => void;
  sourceOf: (message: number) => Message | undefined;
};

const RepliesContext = createContext<Replies | null>(null);
const MessageContext = createContext<number | null>(null);

/** Keeps the owner's replies for the whole chat, so the thread draws their marks and the
 * message box lists and sends them. */
export function RepliesProvider({
  messages,
  children,
}: {
  messages: readonly Message[];
  children: ReactNode;
}) {
  const [replies, setReplies] = useState<Reply[]>([]);
  const [popup, setPopup] = useState<Popup | null>(null);
  const nextId = useRef(0);
  const back = () =>
    document.activeElement instanceof HTMLElement ? document.activeElement : null;

  const close = useCallback(() => {
    setPopup((open) => {
      // Focus goes back where it was when the popup opened, or to the thread's text.
      if (open?.back?.isConnected) requestAnimationFrame(() => open.back?.focus());
      return null;
    });
  }, []);

  const value = useMemo<Replies>(
    () => ({
      replies,
      popup,
      openNew: (pick, at) => setPopup({ kind: "new", pick, at, back: back() }),
      openChange: (id, at) => setPopup({ kind: "change", id, at, back: back() }),
      close,
      add: (pick, note) => {
        setReplies((have) => [...have, { ...pick, id: nextId.current++, note }]);
        document.getSelection()?.removeAllRanges();
        setPopup(null);
      },
      save: (id, note) => {
        setReplies((have) => have.map((reply) => (reply.id === id ? { ...reply, note } : reply)));
        close();
      },
      remove: (id) => {
        setReplies((have) => have.filter((reply) => reply.id !== id));
        setPopup((open) => (open?.kind === "change" && open.id === id ? null : open));
      },
      clear: () => {
        setReplies([]);
        setPopup(null);
      },
      sourceOf: (seq) => messages.find((message) => message.seq === seq),
    }),
    [replies, popup, close, messages],
  );
  return <RepliesContext.Provider value={value}>{children}</RepliesContext.Provider>;
}

export function useReplies(): Replies {
  const replies = useContext(RepliesContext);
  if (!replies) throw new Error("useReplies needs a RepliesProvider.");
  return replies;
}

/** The agent message whose words are drawn inside, for the marks of its replies. */
export function PassageMessage({ message, children }: { message: number; children: ReactNode }) {
  return <MessageContext.Provider value={message}>{children}</MessageContext.Provider>;
}

/** What a reply sends: the stored words between its two ends, and its note. */
export function asPassage({ message, source, start, end, note }: Reply): PassageReply {
  return { message, text: source.slice(start, end), comment: note };
}

/** A reply's words as the screen shows them: no marks, on one line. */
export function replyWords({ source, start, end }: Picked): string {
  return cleanWords(source, start, end).replace(/\s+/g, " ");
}

/** A sent reply's words as the screen showed them, read in the message they came from when
 * the chat still has it. */
function sentWords(text: string, source: Message | undefined): string {
  for (const stored of [source?.text, source?.plan_card?.opening]) {
    const at = stored ? stored.indexOf(text) : -1;
    if (stored && at >= 0) return cleanWords(stored, at, at + text.length);
  }
  return cleanWords(text);
}

// ---- Selecting -------------------------------------------------------------------------

function fieldAt(node: Node) {
  return (node instanceof Element ? node : node.parentElement)?.closest<HTMLElement>(
    "[data-passage-text]",
  );
}

function offsetIn(field: HTMLElement, node: Node, offset: number) {
  const prefix = document.createRange();
  prefix.selectNodeContents(field);
  prefix.setEnd(node, offset);
  return prefix.toString().length;
}

function sourceOffset(field: HTMLElement, offset: number, edge: "start" | "end") {
  let remaining = offset;
  for (const stretch of field.querySelectorAll<HTMLElement>("[data-passage-start]")) {
    const length = (stretch.textContent ?? "").length;
    // At a boundary, use the next visible character for a start and the previous one
    // for an end. This includes hidden markers only when the selection crosses them.
    if (remaining < length || (edge === "end" && remaining === length)) {
      return Number(stretch.dataset.passageStart) + remaining;
    }
    remaining -= length;
  }
  return offset;
}

/** The first and last line boxes of a range; jsdom and old browsers give only the whole. */
function lineBoxes(range: Range): [DOMRect, DOMRect] {
  const rects = typeof range.getClientRects === "function" ? [...range.getClientRects()] : [];
  const lines = rects.filter((rect) => rect.width > 0 || rect.height > 0);
  if (lines.length) return [lines[0], lines[lines.length - 1]];
  const whole = range.getBoundingClientRect();
  return [whole, whole];
}

type Selected = { pick: Picked; first: DOMRect; last: DOMRect };

function selectedIn(thread: HTMLElement, selection: Selection | null): Selected | null {
  if (!selection || selection.isCollapsed || selection.rangeCount !== 1) return null;
  const range = selection.getRangeAt(0);
  const field = fieldAt(range.startContainer);
  if (!field || field !== fieldAt(range.endContainer) || !thread.contains(field)) return null;
  const message = field.closest<HTMLElement>("[data-passage-message]")?.dataset.passageMessage;
  const source = field.dataset.passageText;
  const place = field.dataset.passagePlace ?? "";
  if (!message || !source) return null;

  // Both endpoints belong to this exact text. Use their offsets in the original words,
  // even when the browser collapses spaces or wraps lines on screen.
  const from = offsetIn(field, range.startContainer, range.startOffset);
  const to = offsetIn(field, range.endContainer, range.endOffset);
  if (from === to) return null;
  const start = sourceOffset(field, from, "start");
  const end = sourceOffset(field, to, "end");
  const text = source.slice(start, end);
  if (!text.trim() || Array.from(text).length > MAX_PASSAGE_LENGTH) return null;

  const [first, last] = lineBoxes(range);
  const visible = thread.getBoundingClientRect();
  if (last.bottom <= visible.top || first.top >= visible.bottom) return null;
  return { pick: { message: Number(message), source, place, start, end }, first, last };
}

/** Where a floating thing goes: above `first`, or under `last` without room above, and
 * always whole inside the window. */
function placed(first: DOMRect, last: DOMRect, width: number, height: number) {
  const above = first.top - height - GAP;
  const top = above >= EDGE ? above : last.bottom + GAP;
  return {
    top: Math.max(EDGE, Math.min(top, window.innerHeight - height - EDGE)),
    left: Math.max(EDGE, Math.min(first.left, window.innerWidth - width - EDGE)),
  };
}

/** A ref that puts a floating thing by `first` and `last` once its size is known, before
 * it shows. */
function placeBy(first: DOMRect, last: DOMRect) {
  return (el: HTMLElement | null) => {
    if (!el) return;
    const { top, left } = placed(first, last, el.offsetWidth, el.offsetHeight);
    el.style.top = `${top}px`;
    el.style.left = `${left}px`;
  };
}

/** The floating Reply pill by selected agent words, and the popup that adds or changes a
 * reply. Both stay whole inside the window. */
export function ReplyToSelection({
  thread,
  canPick,
}: {
  thread: RefObject<HTMLDivElement | null>;
  /** False while sending, or once the message holds as many replies as it can. */
  canPick: boolean;
}) {
  const { popup, openNew } = useReplies();
  const [selected, setSelected] = useState<Selected | null>(null);

  useEffect(() => {
    const area = thread.current;
    if (!area) return;
    const move = () => setSelected(selectedIn(area, document.getSelection()));
    const gone = () => setSelected(null);
    document.addEventListener("selectionchange", move);
    area.addEventListener("scroll", gone);
    window.addEventListener("resize", move);
    return () => {
      document.removeEventListener("selectionchange", move);
      area.removeEventListener("scroll", gone);
      window.removeEventListener("resize", move);
    };
  }, [thread]);

  return (
    <>
      {selected &&
        canPick &&
        !popup &&
        createPortal(
          <button
            ref={placeBy(selected.first, selected.last)}
            type="button"
            className="passage-pill"
            // Pressing keeps the selection.
            onPointerDown={(event) => event.preventDefault()}
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => {
              const box = new DOMRect(
                selected.first.left,
                selected.first.top,
                Math.max(selected.first.width, selected.last.right - selected.first.left),
                selected.last.bottom - selected.first.top,
              );
              openNew(selected.pick, box);
              setSelected(null);
            }}
          >
            <ChatIcon size={14} />
            Reply
          </button>,
          document.body,
        )}
      {popup && createPortal(<ReplyPopup key={popupKey(popup)} popup={popup} />, document.body)}
    </>
  );
}

function popupKey(popup: Popup) {
  return popup.kind === "new" ? `new-${popup.pick.start}-${popup.pick.end}` : `change-${popup.id}`;
}

function ReplyPopup({ popup }: { popup: Popup }) {
  const { replies, add, save, remove, close } = useReplies();
  const reply = popup.kind === "change" ? replies.find(({ id }) => id === popup.id) : undefined;
  const pick = popup.kind === "new" ? popup.pick : reply;
  const [note, setNote] = useState(reply?.note ?? "");
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => field.current?.focus(), []);
  if (!pick) return null;

  const done = () => {
    const kept = note.trim();
    if (popup.kind === "new") add(popup.pick, kept);
    else save(popup.id, kept);
  };
  return (
    <div
      ref={placeBy(popup.at, new DOMRect(popup.at.left, popup.at.bottom, popup.at.width, 0))}
      role="dialog"
      aria-label={popup.kind === "new" ? "Reply" : "Change reply"}
      className="passage-pop"
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          close();
        }
      }}
    >
      <q className="passage-pop-quote">{replyWords(pick)}</q>
      <input
        ref={field}
        aria-label="Note"
        placeholder="Add a note (optional)"
        autoComplete="off"
        value={note}
        onChange={(event) => setNote(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.nativeEvent.isComposing) {
            event.preventDefault();
            done();
          }
        }}
      />
      <div className="passage-pop-buttons">
        {popup.kind === "change" && (
          <button type="button" onClick={() => remove(popup.id)}>
            Remove
          </button>
        )}
        <button type="button" onClick={close}>
          Cancel
        </button>
        <button type="button" className="passage-pop-done" onClick={done}>
          {popup.kind === "new" ? "Add" : "Save"}
        </button>
      </div>
    </div>
  );
}

// ---- Marks -----------------------------------------------------------------------------

type Span = { start: number; end: number };
export type Piece = Span & { marked: boolean; badges: number[] };

/**
 * Cuts drawn stretches of stored text where replies start and end. A piece is marked when a
 * reply covers it; a reply's number goes after the last drawn piece it covers, so a badge
 * never sits on hidden marks.
 */
export function markedPieces(stretches: readonly Span[], picks: readonly Span[]): Piece[][] {
  const anchors = picks.map(({ start, end }) => {
    let anchor = -1;
    for (const stretch of stretches) {
      if (stretch.start < end && stretch.end > start) {
        anchor = Math.max(anchor, Math.min(stretch.end, end));
      }
    }
    return anchor;
  });
  return stretches.map((stretch) => {
    const cuts = new Set([stretch.start, stretch.end]);
    for (const [index, pick] of picks.entries()) {
      for (const at of [pick.start, pick.end, anchors[index]]) {
        if (at > stretch.start && at < stretch.end) cuts.add(at);
      }
    }
    const edges = [...cuts].sort((a, b) => a - b);
    return edges.slice(1).map((end, index) => {
      const start = edges[index];
      return {
        start,
        end,
        marked: picks.some((pick) => pick.start < end && pick.end > start),
        badges: picks.flatMap((_, number) => (anchors[number] === end ? [number + 1] : [])),
      };
    });
  });
}

type Numbered = Reply & { number: number };

/** The replies picked from one text of the message being drawn, with their numbers. A card's
 * text is also told apart by its place on the card. */
export function usePicksIn(source: string, message?: number, place = ""): Numbered[] {
  const replies = useContext(RepliesContext)?.replies ?? [];
  const fromContext = useContext(MessageContext);
  const seq = message ?? fromContext;
  return replies
    .map((reply, index) => ({ ...reply, number: index + 1 }))
    .filter((reply) => reply.message === seq && reply.source === source && reply.place === place);
}

/** A reply's numbered badge at the end of its words; a press opens its note. Inside a
 * button, as on an Ideas card row, it is drawn without being a second button. */
export function Badge({ reply, inButton = false }: { reply: Numbered; inButton?: boolean }) {
  const { openChange } = useReplies();
  const open = (target: Element) => openChange(reply.id, target.getBoundingClientRect());
  const label = `Change reply ${reply.number}`;
  return inButton ? (
    <span
      className="passage-badge"
      data-number={reply.number}
      aria-hidden="true"
      onClick={(event) => {
        event.preventDefault();
        event.stopPropagation();
        open(event.currentTarget);
      }}
    />
  ) : (
    <button
      type="button"
      className="passage-badge"
      data-number={reply.number}
      aria-label={label}
      title={label}
      onClick={(event) => open(event.currentTarget)}
    />
  );
}

/** Draws one stretch's pieces: each in `draw`, marked ones on the soft brand ground, each
 * ending reply's badge after it. */
export function MarkedStretch({
  pieces,
  picks,
  draw,
  inButton = false,
}: {
  pieces: Piece[];
  picks: Numbered[];
  draw: (piece: Piece) => ReactNode;
  inButton?: boolean;
}) {
  return pieces.map((piece) => (
    <span key={piece.start} className="passage-piece">
      {piece.marked ? <mark className="passage-mark">{draw(piece)}</mark> : draw(piece)}
      {piece.badges.map((number) => (
        <Badge key={number} reply={picks[number - 1]} inButton={inButton} />
      ))}
    </span>
  ));
}

/** One plain text of an Ideas card, with the marks of its replies. `place` names the text on
 * its card, as its field's `data-passage-place` does. */
export function PickedWords({
  text,
  place,
  inButton = false,
}: {
  text: string;
  place: string;
  inButton?: boolean;
}) {
  const picks = usePicksIn(text, undefined, place);
  if (!picks.length) return text;
  const [pieces] = markedPieces([{ start: 0, end: text.length }], picks);
  return (
    <MarkedStretch
      pieces={pieces}
      picks={picks}
      inButton={inButton}
      draw={({ start, end }) => <span data-passage-start={start}>{text.slice(start, end)}</span>}
    />
  );
}

// ---- Sent ------------------------------------------------------------------------------

/** The replies of a sent message: each quote in clean words, then its note. */
export function SentReplies({ passages }: { passages: readonly PassageReply[] }) {
  const sourceOf = useContext(RepliesContext)?.sourceOf;
  return passages.map((passage, index) => (
    <div key={index} className="passage-sent">
      <blockquote className="passage-quote">
        {sentWords(passage.text, sourceOf?.(passage.message))}
      </blockquote>
      {passage.comment && <p>{passage.comment}</p>}
    </div>
  ));
}
