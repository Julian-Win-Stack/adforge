// The agent's stored text, read as a short list of document marks. Every run of drawn
// words keeps its offset in the stored text, so a selection maps back to the exact words.

type WebLink = { href: string };
export type Run = { text: string; start: number; bold: boolean; italic: boolean; link?: WebLink };

export type Block =
  | { kind: "paragraph"; runs: Run[] }
  | { kind: "heading"; runs: Run[] }
  | { kind: "list"; ordered: boolean; first: number; items: Run[][] }
  | { kind: "table"; head: Run[][]; rows: Run[][][] };

type Line = { start: number; end: number; text: string };

// Tags are still text. Treat each tag as one token so its attributes stay literal too.
const tag = /<!--[^\r\n]*?-->|<\/?[A-Za-z](?:[^<>"'\r\n]|"[^"\r\n]*"|'[^'\r\n]*')*>/y;
const webLink = /\[([^[\]\r\n]+)\]\((https?:\/\/[^\s<>()\\]+)\)/iy;
const lineBreak = /[\r\n\u2028\u2029]/;
const wordCharacter = /[\p{L}\p{N}]/u;
const heading = /^#{1,6}[ \t]+(?=\S)/;
const bullet = /^[ \t]*[-*][ \t]+/;
const numbered = /^[ \t]*(\d{1,9})\.[ \t]+/;
const ruleCell = /^[ \t]*:?-+:?[ \t]*$/;

function lines(text: string): Line[] {
  const found: Line[] = [];
  let start = 0;
  for (const { index } of text.matchAll(/\r?\n/g)) {
    found.push({ start, end: index, text: text.slice(start, index) });
    start = index + (text[index] === "\r" ? 2 : 1);
  }
  found.push({ start, end: text.length, text: text.slice(start) });
  return found;
}

function tagLength(text: string, at: number, to: number) {
  tag.lastIndex = at;
  const match = tag.exec(text);
  return match && at + match[0].length <= to ? match[0].length : 0;
}

function explicitLink(text: string, at: number, to: number) {
  webLink.lastIndex = at;
  const match = webLink.exec(text);
  if (!match) return null;
  const [source, label, href] = match;
  const end = at + source.length;
  if (end > to || !URL.canParse(href)) return null;
  return { end, labelEnd: at + 1 + label.length, link: { href } };
}

function runLength(text: string, at: number, to: number) {
  let end = at;
  while (end < to && text[end] === text[at]) end++;
  return end - at;
}

function isSpace(character: string | undefined) {
  return character === undefined || /\s/.test(character);
}

function canOpen(text: string, at: number, length: number, to: number) {
  if (at + length >= to || isSpace(text[at + length])) return false;
  return text[at] !== "_" || !wordCharacter.test(text[at - 1] ?? "");
}

function canClose(text: string, at: number, length: number, from: number) {
  if (at <= from || isSpace(text[at - 1])) return false;
  return text[at] !== "_" || !wordCharacter.test(text[at + length] ?? "");
}

/** The closing marks for an opening at `at`, on the same line, or null. */
function closing(text: string, at: number, length: number, to: number) {
  let index = at + length;
  while (index < to) {
    const character = text[index];
    if (lineBreak.test(character)) return null;
    const skip = character === "<" ? tagLength(text, index, to) : 0;
    if (skip) {
      index += skip;
      continue;
    }
    const link = character === "[" ? explicitLink(text, index, to) : null;
    if (link) {
      index = link.end;
      continue;
    }
    if (character !== text[at]) {
      index++;
      continue;
    }
    const marks = runLength(text, index, to);
    if (marks === length) {
      if (canClose(text, index, marks, at + length)) return index;
      // A nearer opening of the same marks takes the next closing.
      if (canOpen(text, index, marks, to)) return null;
    }
    index += marks;
  }
  return null;
}

function addRun(runs: Run[], run: Run) {
  if (!run.text) return;
  const last = runs.at(-1);
  if (
    last &&
    last.bold === run.bold &&
    last.italic === run.italic &&
    last.link === run.link &&
    last.start + last.text.length === run.start
  ) {
    last.text += run.text;
    return;
  }
  runs.push(run);
}

function inline(
  text: string,
  from: number,
  to: number,
  bold = false,
  italic = false,
  runs: Run[] = [],
): Run[] {
  const plain = (start: number, end: number) =>
    addRun(runs, { text: text.slice(start, end), start, bold, italic });
  let plainStart = from;
  let index = from;
  while (index < to) {
    const character = text[index];
    if (character === "<") {
      index += tagLength(text, index, to) || 1;
      continue;
    }
    const link = character === "[" ? explicitLink(text, index, to) : null;
    if (link) {
      plain(plainStart, index);
      for (const labelRun of inline(text, index + 1, link.labelEnd, bold, italic)) {
        addRun(runs, { ...labelRun, link: link.link });
      }
      index = link.end;
      plainStart = index;
      continue;
    }
    if (character !== "*" && character !== "_") {
      index++;
      continue;
    }
    const marks = runLength(text, index, to);
    const allowed = character === "*" ? marks <= 3 : marks === 1;
    const end = allowed && canOpen(text, index, marks, to) ? closing(text, index, marks, to) : null;
    if (end === null) {
      index += marks;
      continue;
    }
    plain(plainStart, index);
    inline(text, index + marks, end, bold || marks >= 2, italic || marks !== 2, runs);
    index = end + marks;
    plainStart = index;
  }
  plain(plainStart, to);
  return runs;
}

function cells(text: string, line: Line) {
  const found: { start: number; end: number }[] = [];
  let cellStart = line.start;
  for (let index = line.start; index <= line.end; index++) {
    if (index < line.end && (text[index] !== "|" || text[index - 1] === "\\")) continue;
    found.push({ start: cellStart, end: index });
    cellStart = index + 1;
  }
  // A leading or trailing bar draws no empty cell.
  const blank = ({ start, end }: { start: number; end: number }) => !text.slice(start, end).trim();
  if (found.length > 1 && blank(found[0])) found.shift();
  if (found.length > 1 && blank(found[found.length - 1]) && line.text.trimEnd().endsWith("|")) {
    found.pop();
  }
  return found.map(({ start, end }) => {
    while (start < end && /\s/.test(text[start])) start++;
    while (end > start && /\s/.test(text[end - 1])) end--;
    return inline(text, start, end);
  });
}

function isRule(line: Line | undefined, columns: number) {
  if (!line || !line.text.includes("|")) return false;
  const parts = line.text.trim().replace(/^\|/, "").replace(/\|$/, "").split("|");
  return parts.length === columns && parts.every((part) => ruleCell.test(part));
}

function columnCount(text: string, line: Line) {
  return line.text.includes("|") ? cells(text, line).length : 0;
}

/** Read the agent's stored text as blocks. Anything that is not a known mark stays text. */
export function agentBlocks(text: string): Block[] {
  const all = lines(text);
  const blocks: Block[] = [];
  let paragraph: Line[] = [];
  const endParagraph = () => {
    if (paragraph.length) {
      const runs = inline(text, paragraph[0].start, paragraph[paragraph.length - 1].end);
      blocks.push({ kind: "paragraph", runs });
    }
    paragraph = [];
  };

  for (let index = 0; index < all.length; index++) {
    const line = all[index];
    if (!line.text.trim()) {
      endParagraph();
      continue;
    }
    const columns = columnCount(text, line);
    if (columns && isRule(all[index + 1], columns)) {
      endParagraph();
      const head = cells(text, line);
      const rows: Run[][][] = [];
      index += 2;
      while (index < all.length && all[index].text.trim() && all[index].text.includes("|")) {
        const row = cells(text, all[index]);
        while (row.length < head.length) row.push([]);
        rows.push(row);
        index++;
      }
      index--;
      blocks.push({ kind: "table", head, rows });
      continue;
    }
    const headingMark = heading.exec(line.text);
    if (headingMark) {
      endParagraph();
      const start = line.start + headingMark[0].length;
      blocks.push({
        kind: "heading",
        runs: inline(text, start, line.start + line.text.trimEnd().length),
      });
      continue;
    }
    const numberMark = numbered.exec(line.text);
    const itemMark = numberMark ?? bullet.exec(line.text);
    if (itemMark) {
      endParagraph();
      const ordered = numberMark !== null;
      const runs = inline(text, line.start + itemMark[0].length, line.end);
      const last = blocks.at(-1);
      if (last?.kind === "list" && last.ordered === ordered) {
        last.items.push(runs);
      } else {
        blocks.push({ kind: "list", ordered, first: Number(numberMark?.[1] ?? 1), items: [runs] });
      }
      continue;
    }
    paragraph.push(line);
  }
  endParagraph();
  return blocks;
}

/**
 * The clean words of stored text as the screen shows them: no marks, a table row's cells
 * joined by a space, blocks and rows on their own lines. With `start` and `end`, only the
 * words drawn from that part of the stored text, so a quote reads as it was selected.
 */
export function cleanWords(text: string, start = 0, end = text.length): string {
  const pieces: string[] = [];
  let pending = "";
  const words = (runs: Run[]) => {
    for (const run of runs) {
      const from = Math.max(start, run.start);
      const to = Math.min(end, run.start + run.text.length);
      if (from >= to) continue;
      if (pieces.length) pieces.push(pending);
      pending = "";
      pieces.push(text.slice(from, to));
    }
  };
  const gap = (separator: string) => {
    if (separator === "\n" || !pending) pending = separator;
  };
  for (const block of agentBlocks(text)) {
    gap("\n");
    if (block.kind === "list") {
      for (const item of block.items) {
        gap("\n");
        words(item);
      }
    } else if (block.kind === "table") {
      for (const row of [block.head, ...block.rows]) {
        gap("\n");
        for (const cell of row) {
          gap(" ");
          words(cell);
        }
      }
    } else {
      words(block.runs);
    }
  }
  return pieces.join("").trim();
}
