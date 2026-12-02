/** A web link the owner wrote, as a chip shows it: where it opens and its short name. */
export type OwnerLink = { href: string; label: string };

const LINK = /(?:https?:\/\/|www\.)[^\s<>"]+/gi;
/** What may close a sentence or a bracket right after a link without being part of it. */
const TRAILING = /[.,)\]]+$/;
const TAIL_LENGTH = 28;

/** Takes the web links out of an owner's message: the words left, and each link with a short
 * name ("shop.example › …red-mug") to show under them. A link starts with http://, https:// or
 * www.; a full stop, comma or closing bracket right after it is not part of it. Words that are
 * only punctuation once the links are out count as no words. */
export function ownerLinks(text: string): { words: string; links: OwnerLink[] } {
  const links: OwnerLink[] = [];
  let words = "";
  let from = 0;
  for (const match of text.matchAll(LINK)) {
    const raw = match[0].replace(TRAILING, "");
    const start = match.index;
    const end = start + raw.length;
    let before = text.slice(from, start);
    let after = end;
    if (before.endsWith("(") && text[end] === ")") {
      before = before.slice(0, -1);
      after += 1;
    }
    if (/[\s.,)\]]/.test(text[after] ?? "") || after >= text.length) before = before.trimEnd();
    // A full stop or comma whose sentence already ended, or that only closed the link, goes too.
    if (/[.,]/.test(text[after] ?? "") && /(^|[\s.?!,:;])$/.test(words + before)) after += 1;
    words += before;
    from = after;
    const href = /^www\./i.test(raw) ? `https://${raw}` : raw;
    links.push({ href, label: linkLabel(href) });
  }
  words += text.slice(from);
  if (links.length === 0) return { words: text, links };
  words = words.trim();
  return { words: /[\p{L}\p{N}]/u.test(words) ? words : "", links };
}

/** The site without "www.", then the last part of the path, cut to its last words. */
function linkLabel(href: string): string {
  let url: URL;
  try {
    url = new URL(href);
  } catch {
    return href;
  }
  const site = url.hostname.replace(/^www\./i, "");
  const last = url.pathname.split("/").filter(Boolean).at(-1);
  if (!last) return site;
  let tail = decoded(last);
  if (tail.length > TAIL_LENGTH) {
    tail = tail.slice(-TAIL_LENGTH);
    const cut = tail.search(/[-_]/);
    if (cut >= 0 && cut < tail.length - 1) tail = tail.slice(cut + 1);
  }
  return `${site} › …${tail}`;
}

function decoded(part: string): string {
  try {
    return decodeURIComponent(part);
  } catch {
    return part;
  }
}
