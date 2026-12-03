import type { DrawingPicture, PictureProgressReport } from "./api";

export type TimedPicture = DrawingPicture & { observedAt: number };

export type PictureActivity = {
  active: TimedPicture[];
  departing: TimedPicture[];
  landed: ReadonlyMap<number, DrawingPicture>;
};

export const initialPictureActivity: PictureActivity = {
  active: [],
  departing: [],
  landed: new Map(),
};

export function picturePercent(elapsed: number, usual: number): number {
  return Math.round(95 * (1 - Math.exp((-2.2 * elapsed) / usual)));
}

export function elapsedAt(picture: TimedPicture, time: number): number {
  return picture.elapsed_seconds + Math.max(0, time - picture.observedAt) / 1000;
}

/** Preserve the elapsed time the owner has already seen if a poll arrives late. */
export function updatePictureActivity(
  previous: PictureActivity,
  report: PictureProgressReport,
  observedAt: number,
): PictureActivity {
  if (!previous.active.length && !previous.departing.length && !report.active.length)
    return previous;
  const byKey = new Map(previous.active.map((picture) => [picture.key, picture]));
  const active = report.active.map((picture) => {
    const earlier = byKey.get(picture.key);
    return {
      ...picture,
      usual_seconds: earlier?.usual_seconds ?? picture.usual_seconds,
      elapsed_seconds: earlier
        ? Math.max(picture.elapsed_seconds, elapsedAt(earlier, observedAt))
        : picture.elapsed_seconds,
      observedAt,
    };
  });
  const ongoing = new Set(active.map(({ key }) => key));
  const landedNow = new Set(report.landed.map(({ key }) => key));
  const landed = new Map(previous.landed);
  for (const { key, seq } of report.landed) {
    const picture = byKey.get(key);
    if (picture) landed.set(seq, { ...picture, elapsed_seconds: elapsedAt(picture, observedAt) });
  }
  const leavingNow = previous.active
    .filter(({ key }) => !ongoing.has(key) && !landedNow.has(key))
    .map((picture) => ({
      ...picture,
      elapsed_seconds: elapsedAt(picture, observedAt),
      observedAt,
    }));
  const departing = [
    ...previous.departing.filter(({ key }) => !ongoing.has(key) && !landedNow.has(key)),
    ...leavingNow,
  ];
  return { active, departing, landed };
}
