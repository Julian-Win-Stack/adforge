/** The way to the email thread with a shop, in Instantly or Gmail. Staff only. */
export function OpenThread({ shop, url }: { shop: string; url: string | null }) {
  if (!url) return null;
  return (
    <a
      className="activity-thread tap-area"
      href={url}
      target="_blank"
      rel="noreferrer"
      aria-label={`Open thread with ${shop}`}
    >
      Open thread ↗
    </a>
  );
}
