/** Addresses as the page's record may keep them (spec #2138, "Pages, loads and leaving"): a
 * link's token never leaves the browser whole, a query's values never, and another site is only
 * its host. The server cuts them again. */

const ADDRESS_LIMIT = 300;
const PART_LIMIT = 24;
const KEYS_LIMIT = 20;
const HIDDEN = "…";

/** Words, with a small number or a file ending after them: "password-reset", "video.mp4". */
const WORDS = /^[a-z]+(?:[-_][a-z]+)*(?:-\d{1,6})?(?:\.[a-z0-9]{1,5})?$/;
const NUMBER = /^\d{1,10}$/;
const CHAT = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
/** What follows one of these is a link's secret, however plain it looks. */
const BEFORE_A_SECRET = new Set(["invite", "start", "confirm", "reset", "watch", "shared"]);

/** A path with each part that is not a plain word, a number or a chat's id as "…". */
export function cutPath(path: string): string {
  const parts = path.split(/[?#]/)[0].split("/");
  return parts
    .map((part, index) => {
      if (part === "") return "";
      if (BEFORE_A_SECRET.has(parts[index - 1])) return HIDDEN;
      const plain = part.length <= PART_LIMIT && (WORDS.test(part) || NUMBER.test(part));
      return plain || CHAT.test(part) ? part : HIDDEN;
    })
    .join("/")
    .slice(0, ADDRESS_LIMIT);
}

/** The names of a query's keys, never their values. */
export function queryKeys(search: string): string[] {
  const keys = [...new Set(new URLSearchParams(search).keys())].slice(0, KEYS_LIMIT);
  return keys.map((key) => (/^[a-z][a-z_-]*$/i.test(key) && key.length <= 30 ? key : HIDDEN));
}

/** An address's host, or blank when it is no address. */
export function hostOf(address: string): string {
  try {
    return new URL(address).host;
  } catch {
    return "";
  }
}

/** Where a link leads: a path of this site, another site's host, or the kind of link it is
 * ("mailto"). One of our files keeps its whole path, so the server can say what it is. */
export function linkTo(link: HTMLAnchorElement): string {
  let url: URL;
  try {
    url = new URL(link.getAttribute("href") ?? "", window.location.href);
  } catch {
    return "";
  }
  if (!/^https?:$/.test(url.protocol)) return url.protocol.slice(0, -1);
  if (url.origin !== window.location.origin) return url.host;
  if (url.pathname.startsWith("/media/")) return url.pathname.slice(0, ADDRESS_LIMIT);
  return cutPath(url.pathname);
}

/** Words of an error with each whole address in them cut the same way. */
export function withCutAddresses(words: string): string {
  return words.replace(/https?:\/\/[^\s"'<>)]+/g, (found) => {
    try {
      const url = new URL(found);
      return url.host + (url.origin === window.location.origin ? cutPath(url.pathname) : "");
    } catch {
      return HIDDEN;
    }
  });
}
