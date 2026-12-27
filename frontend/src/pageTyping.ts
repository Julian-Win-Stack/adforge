/** Typing, files and copying (spec #2138): that a box was typed in, for how long and how many
 * characters it holds, how many files came and of what kind, and how much was copied. Never a
 * character of any of it, never a file's name, and no count for a password box. */

import { pageId } from "./lastTouch";
import { areaOf, boxLabel, controlName, cut, NAME_LIMIT, typedBox } from "./pageNames";
import { listen, queue, swallow, type Recording } from "./pageSeen";

const QUIET_MS = 60_000;
const TELL_MS = 10_000;

/** One stretch of typing in one box. */
type Stretch = {
  id: string;
  name: string;
  area: string;
  first: number;
  last: number;
  pasted: boolean;
  chars: number | null;
  /** Changed since it was last reported, and will be again when this fires. */
  timer: ReturnType<typeof setTimeout> | null;
};

/** How many characters a box holds: null for a password box, which is not read at all. */
function held(box: Element): number | null {
  if (box instanceof HTMLInputElement) {
    const secret = box.type === "password" || /password/.test(box.autocomplete);
    return secret ? null : box.value.length;
  }
  if (box instanceof HTMLTextAreaElement) return box.value.length;
  return box.textContent?.length ?? 0;
}

export function startTyping(now: Recording) {
  const stretches = new Map<Element, Stretch>();
  /** Boxes words were just pasted into: their next input is that paste. */
  const pastes = new WeakSet<Element>();

  function tell(box: Element, stretch: Stretch) {
    if (stretch.timer !== null) clearTimeout(stretch.timer);
    stretch.timer = null;
    // A box the app took away keeps the count it had.
    if (box.isConnected) stretch.chars = held(box);
    const { id, name, area, chars, pasted, first, last } = stretch;
    const seconds = Math.round((last - first) / 1000);
    queue({ kind: "typing", id, name, area, seconds, chars, pasted }, first);
  }
  function tellWaiting(box: Element) {
    const stretch = stretches.get(box);
    if (stretch && stretch.timer !== null) tell(box, stretch);
  }

  listen(
    now,
    "input",
    swallow((event) => {
      const box = event.target;
      if (!(box instanceof Element) || !typedBox(box)) return;
      const at = Date.now();
      let stretch = stretches.get(box);
      const fresh = stretch === undefined || at - stretch.last >= QUIET_MS;
      if (stretch === undefined || fresh) {
        if (stretch) tellWaiting(box);
        for (const old of stretches.keys()) if (!old.isConnected) stretches.delete(old);
        stretch = {
          id: pageId(),
          name: cut(boxLabel(box), NAME_LIMIT),
          area: cut(areaOf(box), NAME_LIMIT),
          first: at,
          last: at,
          pasted: false,
          chars: null,
          timer: null,
        };
        stretches.set(box, stretch);
      }
      stretch.last = at;
      stretch.chars = held(box);
      stretch.pasted ||= pastes.delete(box);
      if (fresh) tell(box, stretch);
      const told = stretch;
      // Also after the first key: the count may change with no key, as a sent message's does.
      stretch.timer ??= setTimeout(
        swallow(() => tell(box, told)),
        TELL_MS,
      );
    }),
  );
  listen(
    now,
    "focusout",
    swallow((event) => {
      if (event.target instanceof Element) tellWaiting(event.target);
    }),
  );
  listen(
    now,
    "paste",
    swallow((event) => {
      const box = event.target;
      const files = event.clipboardData?.files.length ?? 0;
      if (files === 0 && box instanceof Element && typedBox(box)) pastes.add(box);
    }),
  );
  now.leaving.push(() => [...stretches.keys()].forEach(tellWaiting));
  now.stops.push(() => {
    for (const { timer } of stretches.values()) if (timer !== null) clearTimeout(timer);
  });
}

/** The kind of a file whose type the browser doesn't know (an iPhone's HEIC on Windows) is read
 * from its ending. */
function kindOf(file: File): "pictures" | "videos" | "others" {
  if (/^image\//.test(file.type) || /\.(heic|heif|avif)$/i.test(file.name)) return "pictures";
  if (/^video\//.test(file.type) || /\.(mov|mkv|m4v)$/i.test(file.name)) return "videos";
  return "others";
}

function filesCame(target: EventTarget | null, how: string, files: FileList | null | undefined) {
  if (!files || files.length === 0) return;
  const element = target instanceof Element ? target : null;
  const named = element && (how === "picker" || typedBox(element));
  const counts = { pictures: 0, videos: 0, others: 0 };
  let bytes = 0;
  for (const file of Array.from(files)) {
    counts[kindOf(file)] += 1;
    bytes += file.size;
  }
  queue({
    kind: "files_picked",
    name: named ? cut(controlName(element), NAME_LIMIT) : "",
    area: element ? cut(areaOf(element), NAME_LIMIT) : "",
    how,
    count: files.length,
    ...counts,
    bytes,
  });
}

export function startFiles(now: Recording) {
  listen(
    now,
    "change",
    swallow((event) => {
      const box = event.target;
      if (box instanceof HTMLInputElement && box.type === "file") {
        filesCame(box, "picker", box.files);
      }
    }),
  );
  listen(
    now,
    "drop",
    swallow((event) => {
      // Dropped on a file box, they come with its change.
      const box = event.target;
      if (box instanceof HTMLInputElement && box.type === "file") return;
      filesCame(box, "drop", event.dataTransfer?.files);
    }),
  );
  listen(
    now,
    "paste",
    swallow((event) => filesCame(event.target, "paste", event.clipboardData?.files)),
  );
}

/** How many characters are selected where a copy was made; null in a password box. */
function selected(box: Element | null): number | null {
  if (box instanceof HTMLInputElement || box instanceof HTMLTextAreaElement) {
    if (held(box) === null) return null;
    const { selectionStart, selectionEnd } = box;
    if (selectionStart !== null && selectionEnd !== null) return selectionEnd - selectionStart;
  }
  return document.getSelection()?.toString().length ?? 0;
}

export function startCopying(now: Recording) {
  const onCopy = swallow((event: ClipboardEvent) => {
    const target = event.target instanceof Element ? event.target : null;
    const box = target && typedBox(target) ? target : null;
    const chars = selected(box);
    // A copy with nothing selected copies nothing.
    if (chars === 0) return;
    queue({
      kind: "copied",
      how: event.type === "cut" ? "cut" : "copy",
      from: box ? "box" : "page",
      chars,
      area: target ? cut(areaOf(target), NAME_LIMIT) : "",
    });
  });
  listen(now, "copy", onCopy);
  listen(now, "cut", onCopy);
}
