import { useEffect, useEffectEvent, useState } from "react";
import { answerPostQuestion, readPostQuestion, type PostAnswerPick } from "./api";

/** The Post question's box under one ad (ticket #1774): asked once the owner has watched the
 * ad, then picked (`answer`), then sent. */
export type PostBox = {
  ad: number;
  watched: boolean;
  answer: PostAnswerPick | null;
  sent: boolean;
};

export type PostQuestion = {
  /** The box to show under this ad's video, or null. */
  box: (ad: number) => PostBox | null;
  pick: (ad: number, answer: PostAnswerPick) => void;
  send: (ad: number, why: string) => void;
  close: (ad: number) => void;
};

/** What the page knows of one chat's boxes. `gone` holds the ads answered or closed on this
 * page: never asked again here, whatever a late answer from the server says. */
type Boxes = {
  session: string | null;
  shown: number | null;
  boxes: ReadonlyMap<number, PostBox>;
  gone: ReadonlySet<number>;
};

/** “Would you post this ad?” under each of a shop's first three finished ads, once its owner
 * has played the ad's finished video to half its length. The server says which ads of the
 * chat are still to be asked about; asked again each time an ad of the chat finishes. The
 * answer goes to staff only.
 *
 * `videos` maps each finished ad to its videos' addresses, so a play on the page that reaches
 * half (or ends) counts. `shown` is the ad the Your ads panel shows (null while it is
 * closed): an answered box stays only until the panel shows another ad or closes. */
export function usePostQuestion({
  sessionId,
  asks,
  videos,
  shown,
  onWatched,
}: {
  sessionId: string | null;
  /** False for staff and for a chat that isn't the signed-in person's own. */
  asks: boolean;
  videos: ReadonlyMap<number, readonly string[]>;
  shown: number | null;
  /** The owner has watched this ad (to half, now or on an earlier visit), asked about or
   * not. May be called again for the same ad. */
  onWatched?: (ad: number) => void;
}): PostQuestion {
  const heardWatched = useEffectEvent((ad: number) => onWatched?.(ad));
  const [held, setHeld] = useState<Boxes>(() => empty(sessionId, shown));
  let state = held;
  if (held.session !== sessionId) {
    // Another chat: nothing of this one's carries over.
    state = empty(sessionId, shown);
    setHeld(state);
  } else if (held.shown !== shown) {
    // The panel showed another ad, or closed: answered boxes go for good.
    const boxes = new Map(held.boxes);
    for (const box of held.boxes.values()) {
      if (box.answer !== null && box.ad !== shown) boxes.delete(box.ad);
    }
    state = { ...held, shown, boxes };
    setHeld(state);
  }
  const enabled = asks && sessionId !== null;
  const finished = [...videos.keys()].sort((a, b) => a - b).join(",");
  const addresses = JSON.stringify(
    [...videos].flatMap(([ad, urls]) => urls.map((url) => [pathOf(url), ad])),
  );

  useEffect(() => {
    if (!asks || sessionId === null || finished === "") return;
    let current = true;
    readPostQuestion(sessionId)
      .then(({ ads, watched }) => {
        if (!current) return;
        setHeld((before) => {
          if (before.session !== sessionId) return before;
          const boxes = new Map(before.boxes);
          for (const { ad, watched } of ads) {
            if (before.gone.has(ad)) continue;
            const kept = boxes.get(ad);
            boxes.set(
              ad,
              kept ? { ...kept, watched: kept.watched || watched } : fresh(ad, watched),
            );
          }
          return { ...before, boxes };
        });
        watched.forEach((ad) => heardWatched(ad));
      })
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [asks, sessionId, finished]);

  // A play on the page of a finished ad's video that reaches half, or its end.
  useEffect(() => {
    if (!enabled) return;
    const byAddress = new Map(JSON.parse(addresses) as [string, number][]);
    function heard(event: Event) {
      const video = event.target;
      if (!(video instanceof HTMLVideoElement)) return;
      // A saved copy plays from a `blob:` address and names its real one in `data-video`.
      const ad = byAddress.get(pathOf(video.dataset.video || video.currentSrc || video.src));
      if (ad === undefined) return;
      const half = Number.isFinite(video.duration) && video.currentTime >= video.duration / 2;
      if (event.type !== "ended" && !half) return;
      heardWatched(ad);
      change(ad, (box) => (box.watched ? box : { ...box, watched: true }), false);
    }
    document.addEventListener("timeupdate", heard, true);
    document.addEventListener("ended", heard, true);
    return () => {
      document.removeEventListener("timeupdate", heard, true);
      document.removeEventListener("ended", heard, true);
    };
  }, [enabled, addresses]);

  /** Changes the ad's box (null: it goes). `answered`: the owner acted on it, so the server
   * is never followed about it again on this page. */
  function change(ad: number, to: (box: PostBox) => PostBox | null, answered = true) {
    setHeld((before) => {
      const box = before.boxes.get(ad);
      if (!box) return before;
      const changed = to(box);
      if (changed === box) return before;
      const boxes = new Map(before.boxes);
      if (changed) boxes.set(ad, changed);
      else boxes.delete(ad);
      return { ...before, boxes, gone: answered ? new Set(before.gone).add(ad) : before.gone };
    });
  }

  function save(ad: number, answer: PostAnswerPick | "closed", why?: string) {
    if (sessionId === null) return;
    // A save that fails is recorded with the page's other failed calls; the box moves on.
    void answerPostQuestion(sessionId, ad, answer, why).catch(() => undefined);
  }

  return {
    box: (ad) => {
      const box = enabled ? state.boxes.get(ad) : undefined;
      return box && box.watched ? box : null;
    },
    pick: (ad, answer) => {
      change(ad, (box) => ({ ...box, answer }));
      save(ad, answer);
    },
    send: (ad, why) => {
      const box = state.boxes.get(ad);
      if (!box?.answer) return;
      change(ad, (one) => ({ ...one, sent: true }));
      save(ad, box.answer, why);
    },
    close: (ad) => {
      const box = state.boxes.get(ad);
      change(ad, () => null);
      // After a pick the box only hides: the pick is the answer.
      if (box && box.answer === null) save(ad, "closed");
    },
  };
}

function empty(session: string | null, shown: number | null): Boxes {
  return { session, shown, boxes: new Map(), gone: new Set() };
}

function fresh(ad: number, watched: boolean): PostBox {
  return { ad, watched, answer: null, sent: false };
}

function pathOf(address: string): string {
  try {
    return new URL(address, window.location.href).pathname;
  } catch {
    return address;
  }
}
