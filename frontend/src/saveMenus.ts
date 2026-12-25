import type { MouseEvent } from "react";

/** The props that keep a video's file out of the browser's own save menus while its download
 * is locked: no Download in the player's menu and no right-click menu (spec #2083). Added to
 * any `controlsList` the player already has. */
export function saveMenusOff(
  locked: boolean,
  controlsList?: string,
): { controlsList?: string; onContextMenu?: (event: MouseEvent) => void } {
  if (!locked) return { controlsList };
  return {
    controlsList: controlsList ? `${controlsList} nodownload` : "nodownload",
    onContextMenu: (event) => event.preventDefault(),
  };
}
