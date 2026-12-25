import { useEffect, useEffectEvent, useState } from "react";
import {
  answerPostQuestion,
  readPostQuestion,
  type PostAnswerPick,
  type PostQuestionAd,
} from "./api";

/** The Post question's box under one ad (ticket #1774): asked once the owner has watched the
 * ad, then picked (`answer`), then sent. */
export type PostBox = {
  ad: number;
  watched: boolean;
  /** The account's first ad (ticket #2074). */
  first: boolean;
  /** They watched the ad again after the box showed, on this visit or an earlier one. */
  again: boolean;
  answer: PostAnswerPick | null;
  sent: boolean;
  /** The box has been on screen on this page. */
  seen: boolean;
  /** Since then the video plays from its start, so reaching half now is a second watch. */
  replaying: boolean;
};

/** A play going through this first part of the ad is a watch from its start. */
const NEAR_START = 0.1;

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
      else if (box.ad === held.shown && box.watched) boxes.set(box.ad, { ...box, seen: true });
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
          for (const said of ads) {
            if (before.gone.has(said.ad)) continue;
            const kept = boxes.get(said.ad) ?? fresh(said);
            boxes.set(said.ad, {
              ...kept,
              watched: kept.watched || said.watched,
              again: kept.again || said.watched_again,
            });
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
      if (event.type !== "ended" && !half) {
        // Not a little step back, nor looking for a place while paused.
        if (video.paused || !(video.currentTime < video.duration * NEAR_START)) return;
        change(
          ad,
          (box, shown) =>
            box.watched && !box.replaying && (box.seen || shown === ad)
              ? { ...box, replaying: true }
              : box,
          false,
        );
        return;
      }
      heardWatched(ad);
      change(
        ad,
        (box) =>
          box.watched && !box.replaying
            ? box
            : { ...box, watched: true, again: box.again || box.replaying, replaying: false },
        false,
      );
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
  function change(
    ad: number,
    to: (box: PostBox, shown: number | null) => PostBox | null,
    answered = true,
  ) {
    setHeld((before) => {
      const box = before.boxes.get(ad);
      if (!box) return before;
      const changed = to(box, before.shown);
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

function fresh({ ad, watched, first, watched_again: again }: PostQuestionAd): PostBox {
  return { ad, watched, first, again, answer: null, sent: false, seen: false, replaying: false };
}

function pathOf(address: string): string {
  try {
    return new URL(address, window.location.href).pathname;
  } catch {
    return address;
  }
}
