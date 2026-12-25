import { createContext, useContext } from "react";
import { saveMenusOff } from "./saveMenus";

/** What a press on Download does while the signed-in account may not download (spec #2083):
 * it opens the offer. Null when downloads are open, as the server says. */
export const DownloadLock = createContext<(() => void) | null>(null);

/** The props every player of a video the Producer made takes, so that a locked account can't
 * save the file from the browser's own menus either. */
export function useSaveMenus(controlsList?: string) {
  return saveMenusOff(useContext(DownloadLock) !== null, controlsList);
}
