/** Names an ad blocker hides. EasyList, the list behind uBlock Origin and AdBlock, hides
 * `.ads-panel`, `.ad-bar`, `.adcard` and `div[aria-label="Ads"]` on every site, so a piece of
 * the app named that way never shows for an owner who runs one. The app's own pieces are
 * named for what they hold instead. */

/** Ordinary words that only start like "ad". Add one here when the check names it wrongly. */
const PLAIN_WORDS = new Set([
  "adapt",
  "add",
  "added",
  "adding",
  "address",
  "adds",
  "adjust",
  "admin",
  "advance",
  "advanced",
  "advice",
]);

const ADVERT_LABELS = new Set([
  "ad",
  "ads",
  "advert",
  "adverts",
  "advertisement",
  "advertising",
  "sponsored",
]);

/** Whether one of a class's or id's words is, or starts as, "ad" or "sponsor": `ads-panel`,
 * `in-ad`, `adcard`, `adPanel`, `sponsored-by`. */
export function readsLikeAnAdvert(name: string): boolean {
  return name
    .replace(/([a-z0-9])([A-Z])/g, "$1-$2")
    .toLowerCase()
    .split(/[-_]/)
    .some((word) => /^(ad|sponsor)/.test(word) && !PLAIN_WORDS.has(word));
}

/** Whether a label is an advert word and nothing else. */
export function isAnAdvertWord(label: string): boolean {
  return ADVERT_LABELS.has(label.trim().toLowerCase());
}
