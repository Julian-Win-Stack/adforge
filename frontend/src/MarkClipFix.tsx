import type { RefObject } from "react";
import type { MarkFixSource } from "./MarkFixPanel";
import { cancelPreparing } from "./usePlayThrough";

export type OpenMarkFix = (source: MarkFixSource, trigger: HTMLButtonElement) => void;

export type ClipFixAction = {
  source: Omit<MarkFixSource, "sceneTimes" | "initialTime">;
  name?: string;
  open: OpenMarkFix;
};

export function clipFixName(scene: number | undefined, adLabel?: string) {
  const name = scene === undefined ? "Clip" : `Scene ${scene} clip`;
  return adLabel ? `${adLabel} · ${name}` : name;
}

/** Use the version number from the clip's saved label. */
export function clipFixTitle(name: string, version?: string) {
  const number = version?.match(/^v\d+\b/)?.[0];
  return number ? `${name} · ${number}` : name;
}

export function MarkClipFix({
  action,
  player,
}: {
  action: ClipFixAction;
  player: RefObject<HTMLVideoElement | null>;
}) {
  return (
    <button
      type="button"
      className="results-panel-mark-fix clip-mark-fix tap-area"
      aria-label={`Mark a fix on ${action.name ?? action.source.label}`}
      onClick={(event) => {
        const video = player.current;
        const initialTime = video?.currentTime;
        cancelPreparing(video);
        video?.pause();
        action.open({ ...action.source, sceneTimes: [], initialTime }, event.currentTarget);
      }}
    >
      Mark a fix
    </button>
  );
}
