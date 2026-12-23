/** How far a video was watched, as a thin line beside the words that say it. Nothing when it
 * was watched to the end or its length is not known. */
export function WatchBar({ furthest, length }: { furthest: number | null; length: number | null }) {
  if (furthest === null || !length) return null;
  return (
    <span className="watch-bar" aria-hidden="true">
      <span style={{ width: `${Math.min(100, (furthest / length) * 100)}%` }} />
    </span>
  );
}
