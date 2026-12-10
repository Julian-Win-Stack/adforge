/** The numbers a founding offer text's placeholders are filled with (spec #1544). */
export type OfferNumbers = {
  ads: number | string;
  price: number | string;
  spots: number | string;
  freeAds: number;
};

/** The text with {ads}, {price}, {spots} and {free_ads} filled in, as a shop sees it. Any
 * other placeholder, such as {terms}, stays as it is. The server fills what shops see; the
 * Offer page fills its preview here, as the owner types. */
export function fillOffer(text: string, numbers: OfferNumbers): string {
  const values: Record<string, string> = {
    ads: String(numbers.ads),
    price: `$${numbers.price}`,
    spots: String(numbers.spots),
    free_ads: String(numbers.freeAds),
  };
  return text.replace(/\{(\w+)\}/g, (whole, name: string) => values[name] ?? whole);
}

/** A box's lines as stored, one per line, without empty ones. */
export function offerLines(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
}
