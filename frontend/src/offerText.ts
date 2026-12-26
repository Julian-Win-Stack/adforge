import type { ShopOffer } from "./api";

/** What a press of a locked Download asks for, by the box it opens: the title over it, in the
 * app and on a sent ad's page (ticket #2115). */
export const DOWNLOAD_ASKS: Record<ShopOffer["kind"], string> = {
  card: "Add your card to download this ad",
  pay: "Pay to download this ad",
  retry: "Fix your payment to download this ad",
};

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

/** A box line below the headline as a row: a bold lead and the quieter detail after the
 * first "|". A line without one is all lead. */
export function offerRow(line: string): { lead: string; detail: string } {
  const split = line.indexOf("|");
  if (split < 0) return { lead: line.trim(), detail: "" };
  return { lead: line.slice(0, split).trim(), detail: line.slice(split + 1).trim() };
}
