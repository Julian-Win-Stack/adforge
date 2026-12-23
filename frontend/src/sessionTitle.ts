/** What a chat with no name of its own is called. */
export const UNTITLED = "Untitled";

/** The link of an email thread with a shop, in Instantly or Gmail, up to the next space. The
 * server reads the shop from it (backend/outreach/chats.py), so the saved name keeps it. */
const THREAD_LINK =
  /(?:https?:\/\/)?(?:app\.instantly\.ai\/app\/unibox\/|mail\.google\.com\/mail\/)\S*/gi;

function withoutThreadLink(name: string): string {
  const left = name.replace(THREAD_LINK, " ");
  if (left === name) return name;
  // What joined the link to the rest goes with it.
  return left.replace(/\s+/g, " ").replace(/^[\s·|:,–—-]+|[\s·|:,–—-]+$/g, "");
}

/** What a session is called on screen. The server names it after the first thing the owner
 * typed, which is usually the product's link, and links all look alike, so a name that
 * starts with one shows the product the link names and the shop. The idea can follow either
 * the link or the product name. Any other name shows as it is. For staff the link of a shop's
 * email thread is left out: it says which shop the chat is for, and only fills the line. */
export function sessionTitleParts(
  session: { name: string },
  { staff = false } = {},
): { main: string; site?: string } {
  const name = staff ? withoutThreadLink(session.name) : session.name;
  if (name === "") return { main: UNTITLED };
  const [first] = name.split(" ");
  if (!/^(https?:\/\/|www\.)/i.test(first)) return { main: name };
  let link: URL;
  try {
    link = new URL(/^www\./i.test(first) ? `https://${first}` : first);
  } catch {
    return { main: name };
  }
  // Keep the shop as typed, including Unicode, with any credentials and port left out.
  const authority = first.replace(/^https?:\/\//i, "").split(/[/?#\\]/)[0];
  const host = authority.slice(authority.lastIndexOf("@") + 1);
  const site = host.startsWith("[")
    ? host.slice(0, host.indexOf("]") + 1)
    : host.split(":")[0].replace(/^www\./i, "");
  const product = productIn(link.pathname);
  const ideaStart = name.indexOf(" · ", first.length);
  const idea = ideaStart === -1 ? "" : name.slice(ideaStart);
  return product ? { main: product + idea, site } : { main: site + idea };
}

export function sessionTitle(session: { name: string }, options?: { staff?: boolean }): string {
  const { main, site } = sessionTitleParts(session, options);
  return site ? `${main} · ${site}` : main;
}

/** Path parts that say where a product is, not which. */
const NOT_A_PRODUCT = new Set([
  "products",
  "product",
  "p",
  "dp",
  "gp",
  "ip",
  "item",
  "items",
  "itm",
  "listing",
  "ref",
  "shop",
]);

/** A code, not a name: "B07X4Q2ABC", "A-87654321", "123456789". */
const CODE = /^[a-z]{0,3}[-_]?\d[\da-z]*$/i;

/** The product a link's path names, in words: its last part that is a name, as
 * "/products/mens-tree-runners" or "/Bamboo-Toothbrush/dp/B07X4Q2ABC". A word the server
 * cut short ("…") is left out. Null for none. */
function productIn(path: string): string | null {
  const names = path
    .split("/")
    .map((part) => decoded(part).replace(/\.html?$/i, ""))
    .filter(
      (part) =>
        /[a-z]/i.test(part) &&
        !part.includes("=") &&
        !CODE.test(part) &&
        !NOT_A_PRODUCT.has(part.toLowerCase()),
    )
    .map((part) => part.split(/[-_ ]+/).filter((word) => word !== "" && !word.endsWith("…")))
    .filter((words) => words.length > 0);
  const named = names.at(-1);
  if (named === undefined) return null;
  return named.map((word) => word[0].toUpperCase() + word.slice(1)).join(" ");
}

/** A path part as typed, its %-escapes read; one with a broken escape is kept as it is. */
function decoded(part: string): string {
  try {
    return decodeURIComponent(part);
  } catch {
    return part;
  }
}
