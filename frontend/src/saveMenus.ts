import type { MouseEvent, VideoHTMLAttributes } from "react";

function swallow(event: MouseEvent) {
  event.preventDefault();
}

/** What a `<video>` whose download is locked is given (spec #2083): the browser's own Download
 * and its right-click menu are off. `controlsList` is what the player sets already. */
export function saveMenusOff(
  locked: boolean,
  controlsList?: string,
): Pick<VideoHTMLAttributes<HTMLVideoElement>, "controlsList" | "onContextMenu"> {
  if (!locked) return { controlsList };
  return {
    controlsList: [controlsList, "nodownload"].filter(Boolean).join(" "),
    onContextMenu: swallow,
  };
}
