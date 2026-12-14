/** Whether the thread should keep following the newest message after a scroll event.
 * `top` is where the thread is now, `placedAt` where it was at the last scroll event or the
 * last time the code put it at the bottom. Near the bottom always follows; scrolling up
 * from there stops following; anything else, like the code's own scroll event landing
 * after more loaded below, changes nothing. */
export function nextFollowing({
  top,
  placedAt,
  nearBottom,
  following,
}: {
  top: number;
  placedAt: number;
  nearBottom: boolean;
  following: boolean;
}): boolean {
  if (nearBottom) return true;
  if (top < placedAt - 1) return false;
  return following;
}

/** How far below the top of the visible thread a card or question row is placed, so its
 * first line doesn't touch the edge. */
export const PLACE_GAP = 8;

/** Where an open Ideas card that just appeared puts the thread (spec #1677, ticket #1678):
 * from the card's top when the thread is following the newest message and the card is
 * taller than the visible thread; `null` to follow the newest message as before. Sizes are
 * in the thread's scrolled coordinates: `cardTop` is the card's distance from the top of
 * everything the thread holds. */
export function cardArrivalTop({
  following,
  cardTop,
  cardHeight,
  viewHeight,
}: {
  following: boolean;
  cardTop: number;
  cardHeight: number;
  viewHeight: number;
}): number | null {
  if (!following || cardHeight <= viewHeight) return null;
  return cardTop - PLACE_GAP;
}

/** Where moving to another question of the card puts the thread: its "Question N of M" row
 * at the top when the row isn't fully inside the visible thread; `null` to leave it. */
export function questionTop({
  rowTop,
  rowHeight,
  viewTop,
  viewHeight,
}: {
  rowTop: number;
  rowHeight: number;
  viewTop: number;
  viewHeight: number;
}): number | null {
  if (rowTop >= viewTop && rowTop + rowHeight <= viewTop + viewHeight) return null;
  return rowTop - PLACE_GAP;
}

/** The event an Ideas card's "Question N of M" row sends, bubbling, when the card moves to
 * another question; the thread listens for it. */
export const QUESTION_SHOWN = "plan-card-question-shown";
