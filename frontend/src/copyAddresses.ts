/** The real address of each saved copy a player was given, by the copy's `blob:` address. Kept
 * after the player is gone: a screen recording may name one a moment later. */
const copies = new Map<string, string>();

/** An address a player can play a saved copy from. Who makes it revokes it. */
export function copyAddress(copy: Blob, url: string): string {
  const made = URL.createObjectURL(copy);
  copies.set(made, new URL(url, location.href).href);
  return made;
}

/** `text` with each saved copy's `blob:` address, which plays only in this page, changed to
 * the video's real one. */
export function withRealAddresses(text: string): string {
  if (copies.size === 0) return text;
  return text.replace(/blob:[^"'#\\)\s]+/g, (found) => copies.get(found) ?? found);
}
