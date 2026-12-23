/** Whether a message has a link to the shop whose page Start its ad typed in, and not only to
 * another shop's. On a site many shops share, such as Etsy, that takes the very same page. */
export function linksToShop(message: string, page: { url: string; shared: boolean }): boolean {
  const its = place(page.url);
  if (its === null) return false;
  return message.split(/\s+/).some((word) => {
    const one = place(word.replace(/^[("'<[]+|[)"'>\].,;:!?]+$/g, ""));
    if (one === null) return false;
    if (page.shared) return one.host === its.host && one.path === its.path;
    // "shop.brand.com" is the shop on "brand.com" too.
    return `.${one.host}`.endsWith(`.${its.host}`) || `.${its.host}`.endsWith(`.${one.host}`);
  });
}

/** Where a link leads, "www.", what follows "?" and a last "/" left out. Null for any other word. */
function place(word: string): { host: string; path: string } | null {
  if (!/^(https?:\/\/)?[^\s/@]+\.[a-z]{2,}([/?#:]|$)/i.test(word)) return null;
  try {
    const link = new URL(/^https?:\/\//i.test(word) ? word : `https://${word}`);
    return { host: link.hostname.replace(/^www\./, ""), path: link.pathname.replace(/\/+$/, "") };
  } catch {
    return null;
  }
}
