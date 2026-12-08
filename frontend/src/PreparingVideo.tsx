/** Shown over a video while it loads enough to play through without stopping (spec #1413).
 * The video's own controls stay usable underneath. */
export function PreparingVideo({ progress }: { progress: number }) {
  return (
    <div className="video-preparing">
      <div className="video-preparing-box">
        <span role="status">Preparing your video…</span>
        <span className="video-preparing-bar" aria-hidden="true">
          <span style={{ width: `${Math.round(Math.min(1, Math.max(0, progress)) * 100)}%` }} />
        </span>
      </div>
    </div>
  );
}
