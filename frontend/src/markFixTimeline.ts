import type { SceneTime } from "./api";

type TimelinePart = { scene: number | null; start: number; end: number };

export function sceneAt(times: readonly SceneTime[], at: number): number | null {
  return times.find(({ start, end }) => start <= at && at < end)?.scene ?? null;
}

export function timelineParts(times: readonly SceneTime[], duration: number): TimelinePart[] {
  if (!Number.isFinite(duration) || duration <= 0) return [];

  const parts: TimelinePart[] = [];
  let cursor = 0;
  for (const time of times) {
    const start = Math.max(cursor, time.start);
    const end = Math.min(duration, time.end);
    if (end <= start) continue;
    if (cursor < start) parts.push({ scene: null, start: cursor, end: start });
    parts.push({ scene: time.scene, start, end });
    cursor = end;
  }
  if (cursor < duration) parts.push({ scene: null, start: cursor, end: duration });
  return parts;
}

export function stepTime(at: number, direction: -1 | 1, duration: number): number {
  const next = Math.round((at + direction / 10) * 10000) / 10000;
  return Math.max(0, Math.min(duration, next));
}
