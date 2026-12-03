import type { Attachment, MessageFixes } from "./api";
import { clock } from "./FinishedAd";

export function MarkedFixes({
  marked: { video, fixes },
  attachments,
}: {
  marked: MessageFixes;
  attachments: readonly Attachment[];
}) {
  const photos = new Map(
    attachments
      .filter((attachment) => attachment.kind === "picture")
      .map(({ position, url }) => [position, url]),
  );
  return (
    <div className="bubble marked-fixes">
      <strong>
        {fixes.length} {fixes.length === 1 ? "fix" : "fixes"} on {video.label}
        {!video.newest && " · earlier version"}
      </strong>
      <ul className="marked-fix-list" role="list">
        {fixes.map((fix) => (
          <li key={fix.number} className="marked-fix-row">
            <div className="marked-fix-frame">
              {fix.picture && (
                <a href={fix.picture} target="_blank" rel="noreferrer">
                  <img
                    src={fix.picture}
                    alt={`Marked frame for fix ${fix.number}`}
                    loading="lazy"
                  />
                </a>
              )}
            </div>
            <div className="marked-fix-copy">
              <div className="marked-fix-time">
                {fix.scene === null ? clock(fix.at) : `Scene ${fix.scene} · ${clock(fix.at)}`}
              </div>
              <div className="marked-fix-detail">
                <p>{fix.words}</p>
                {fix.photos.map((position) => {
                  const url = photos.get(position);
                  return url ? (
                    <a key={position} href={url} target="_blank" rel="noreferrer">
                      <img src={url} alt={`Photo you attached (${position})`} loading="lazy" />
                    </a>
                  ) : null;
                })}
              </div>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
