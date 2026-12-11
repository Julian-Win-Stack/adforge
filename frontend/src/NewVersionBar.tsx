import { reloadFor, useNewVersion } from "./newVersion";

/** Moves an open tab to the new app after a deploy (issue #1581): by itself when nothing
 * would be lost, or at once from this bar's Reload button while something is unsent. */
export function NewVersionBar({ current, reload }: { current?: string; reload?: () => void }) {
  const newer = useNewVersion(current, reload);
  if (newer === null) return null;
  return (
    <div className="version-bar" role="status">
      <span>A new version is ready.</span>
      <button
        type="button"
        className="text-button primary"
        onClick={() => reloadFor(newer, reload)}
      >
        Reload
      </button>
    </div>
  );
}
