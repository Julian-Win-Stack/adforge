import { useEffect, useState, type RefObject } from "react";
import type { PassageReply } from "./api";

export const MAX_PASSAGES = 10;
const MAX_PASSAGE_LENGTH = 2000;
const REPLY_ROOM = 40;

type SelectedPassage = Pick<PassageReply, "message" | "text">;
type ReplyPosition = { passage: SelectedPassage; top: number; left: number };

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

function replyAt(thread: HTMLElement, selection: Selection | null): ReplyPosition | null {
  if (!selection || selection.isCollapsed || selection.rangeCount !== 1) return null;
  const range = selection.getRangeAt(0);
  const field = fieldAt(range.startContainer);
  if (!field || field !== fieldAt(range.endContainer) || !thread.contains(field)) return null;
  const message = field.closest<HTMLElement>("[data-passage-message]")?.dataset.passageMessage;
  const source = field.dataset.passageText;
  if (!message || !source) return null;

  // Both endpoints belong to this exact text. Use their offsets in the original words,
  // even when the browser collapses spaces or wraps lines on screen.
  const start = offsetIn(field, range.startContainer, range.startOffset);
  const end = offsetIn(field, range.endContainer, range.endOffset);
  if (start === end) return null;
  const text = source.slice(sourceOffset(field, start, "start"), sourceOffset(field, end, "end"));
  if (!text.trim() || Array.from(text).length > MAX_PASSAGE_LENGTH) return null;

  const rect = range.getBoundingClientRect();
  const visible = thread.getBoundingClientRect();
  if (rect.bottom <= visible.top || rect.top >= visible.bottom) return null;
  const top =
    rect.bottom + REPLY_ROOM <= visible.bottom
      ? rect.bottom + 5
      : Math.max(visible.top, rect.top - REPLY_ROOM);
  return {
    passage: { message: Number(message), text },
    top,
    left: Math.max(8, Math.min(rect.left, window.innerWidth - 72)),
  };
}

export function ReplyToSelection({
  thread,
  onReply,
}: {
  thread: RefObject<HTMLDivElement | null>;
  onReply: (passage: SelectedPassage) => void;
}) {
  const [reply, setReply] = useState<ReplyPosition | null>(null);

  useEffect(() => {
    const area = thread.current;
    if (!area) return;
    const move = () => setReply(replyAt(area, document.getSelection()));
    document.addEventListener("selectionchange", move);
    area.addEventListener("scroll", move);
    window.addEventListener("resize", move);
    return () => {
      document.removeEventListener("selectionchange", move);
      area.removeEventListener("scroll", move);
      window.removeEventListener("resize", move);
    };
  }, [thread]);

  if (!reply) return null;
  return (
    <button
      type="button"
      className="passage-reply"
      style={{ top: reply.top, left: reply.left }}
      onPointerDown={(event) => event.preventDefault()}
      onClick={() => {
        document.getSelection()?.removeAllRanges();
        setReply(null);
        onReply(reply.passage);
      }}
    >
      Reply
    </button>
  );
}
