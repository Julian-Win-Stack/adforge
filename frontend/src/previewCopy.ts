import { useEffect, type RefObject } from "react";

/** A preview copy missing when its player first asks takes the server about 12 seconds to make,
 * once a worker is free (spec #2083). Until then every ask is refused, and the player asks again:
 * soon at first, then less and less often. */
const FIRST_AGAIN_MS = 2000;
const SLOWER = 1.15;
const LAST_AGAIN_MS = 30_000;

/** Whether an address is a finished ad's preview copy, in the app or on a shared link. */
export function isPreviewCopy(address: string): boolean {
  return address.includes("/previews/") || address.includes("copy=preview");
}

/** Has a player ask again for a preview copy that isn't made yet. `source` is the address it
 * plays. Any other video that fails to load is left as it is. */
export function useAskAgain(video: RefObject<HTMLVideoElement | null>, source: string) {
  useEffect(() => {
    const player = video.current;
    if (!player || !isPreviewCopy(source)) return;
    let wait = FIRST_AGAIN_MS;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const again = () => {
      clearTimeout(timer);
      timer = setTimeout(() => player.load(), wait);
      wait = Math.min(LAST_AGAIN_MS, wait * SLOWER);
    };
    player.addEventListener("error", again);
    if (player.error) again();
    return () => {
      player.removeEventListener("error", again);
      clearTimeout(timer);
    };
  }, [video, source]);
}
