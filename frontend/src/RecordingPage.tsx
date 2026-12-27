import { useCallback, useEffect, useRef, useState } from "react";
import type { Replayer } from "@rrweb/replay";
import type { eventWithTime } from "@rrweb/types";
import "@rrweb/replay/dist/style.css";
import { ApiError } from "./api";
import { recordingEvents } from "./activityApi";
import { clock, dateTime, duration } from "./activityParts";
import { stretchAt, withoutAway, type Stretch } from "./recordingTimes";

const SPEEDS = [1, 2, 4, 8];

/** The recording an address names: `/activity/<user id>/recordings/<page load>?at=<time>`,
 * where `at` is the visit or the moment it was opened from. */
export type RecordingLink = { person: number; page: string; at: string | null };

export function recordingInPath(): RecordingLink | null {
  const found = window.location.pathname.match(/^\/activity\/(\d+)\/recordings\/([\w-]+)\/?$/);
  if (!found) return null;
  const at = new URLSearchParams(window.location.search).get("at");
  return { person: Number(found[1]), page: found[2], at };
}

export function recordingAddress({ person, page, at }: RecordingLink): string {
  const asked = at === null ? "" : `?at=${encodeURIComponent(at)}`;
  return `/activity/${person}/recordings/${page}${asked}`;
}

/** How long before the asked moment the player opens, so what led to it is seen too. */
const LEAD_MS = 2_000;

/** Where in the player the recording opens: just before the moment `at`, a visit or anything
 * done in one, or at the nearest time the page was on screen. */
function startAt(stretches: Stretch[], at: string | null): number {
  const wanted = at === null ? NaN : new Date(at).getTime();
  if (Number.isNaN(wanted)) return stretches[0].at;
  const off = (one: Stretch) => Math.max(one.began - wanted, wanted - (one.began + one.length), 0);
  const {
    began,
    length,
    at: place,
  } = stretches.reduce((best, one) => (off(one) < off(best) ? one : best));
  return place + Math.max(0, Math.min(length, wanted - began) - LEAD_MS);
}

type Loaded = { events: eventWithTime[]; stretches: Stretch[]; start: number };

/** Staff only: one shop owner's screen while they used the app, from opening it to leaving,
 * as a page of its own. Its pictures and videos load with the staff member's own sign-in. */
export function RecordingPage({ link }: { link: RecordingLink }) {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let stale = false;
    recordingEvents(link.person, link.page)
      .then((events) => {
        if (stale) return;
        const cut = withoutAway(events);
        // The player needs a picture of the page and one thing after it.
        if (cut.events.length < 2) return setError("This recording is empty.");
        setLoaded({ ...cut, start: startAt(cut.stretches, link.at) });
      })
      .catch((e: unknown) => {
        if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load the recording.");
      });
    return () => {
      stale = true;
    };
  }, [link]);

  return (
    <main className="recording-page" aria-label="Screen recording">
      <a className="recording-back tap-area" href={`/activity/${link.person}`}>
        Back to the timeline
      </a>
      {error !== null ? (
        <p role="alert" className="activity-error">
          {error}
        </p>
      ) : loaded === null ? (
        <p role="status">Getting the recording...</p>
      ) : (
        <Player {...loaded} />
      )}
    </main>
  );
}

function Player({ events, stretches, start }: Loaded) {
  const stage = useRef<HTMLDivElement>(null);
  const player = useRef<Replayer | null>(null);
  const [ready, setReady] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [now, setNow] = useState(start);
  const [speed, setSpeed] = useState(1);
  const total = events[events.length - 1].timestamp - events[0].timestamp;

  useEffect(() => {
    const root = stage.current!;
    let made: Replayer | null = null;
    let gone = false;
    const fit = () => {
      const shown = root.querySelector<HTMLElement>(".replayer-wrapper");
      const frame = shown?.querySelector("iframe");
      const [width, height] = [Number(frame?.width), Number(frame?.height)];
      if (!shown || !width || !height) return;
      const scale = Math.min(root.clientWidth / width, root.clientHeight / height, 1);
      shown.style.transform = `translate(-50%, -50%) scale(${scale})`;
    };
    const room = new ResizeObserver(fit);
    void import("@rrweb/replay").then(({ Replayer }) => {
      if (gone) return;
      made = new Replayer(events, { root, mouseTail: false, showWarning: false });
      made.on("resize", fit);
      made.on("finish", () => setPlaying(false));
      made.pause(start);
      player.current = made;
      setReady(true);
      room.observe(root);
      fit();
    });
    return () => {
      gone = true;
      room.disconnect();
      player.current = null;
      made?.destroy();
    };
  }, [events, start]);

  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(
      () => setNow(Math.min(player.current?.getCurrentTime() ?? 0, total)),
      200,
    );
    return () => window.clearInterval(timer);
  }, [playing, total]);

  const go = useCallback((to: number, play: boolean) => {
    setNow(to);
    setPlaying(play);
    if (play) player.current?.play(to);
    else player.current?.pause(to);
  }, []);

  const stretch = stretchAt(stretches, now);
  return (
    <>
      <div className="recording-stage" ref={stage} />
      <div className="recording-controls">
        <button
          type="button"
          className="recording-play tap-area"
          disabled={!ready}
          onClick={() => go(!playing && now >= total ? 0 : now, !playing)}
        >
          {playing ? "Pause" : "Play"}
        </button>
        <input
          type="range"
          aria-label="Place in the recording"
          disabled={!ready}
          min={0}
          max={total}
          value={now}
          onChange={(event) => go(Number(event.target.value), playing)}
        />
        <span className="recording-time">
          {clock(now / 1000)} / {clock(total / 1000)}
        </span>
        <select
          aria-label="Speed"
          disabled={!ready}
          value={speed}
          onChange={(event) => {
            const to = Number(event.target.value);
            setSpeed(to);
            player.current?.setConfig({ speed: to });
          }}
        >
          {SPEEDS.map((one) => (
            <option key={one} value={one}>
              {one}x
            </option>
          ))}
        </select>
      </div>
      <p className="recording-when">
        {dateTime(new Date(stretch.began + now - stretch.at).toISOString())}
      </p>
      {stretches.length > 1 && (
        <ol className="recording-stretches" aria-label="Times on the page">
          {stretches.map((one) => (
            <li key={one.at}>
              {one.away > 0 && <span>Away {duration(one.away / 1000)}, then </span>}
              <button
                type="button"
                className="tap-area"
                aria-current={one === stretch || undefined}
                disabled={!ready}
                onClick={() => go(one.at, playing)}
              >
                {dateTime(new Date(one.began).toISOString())}
              </button>
              <span> on the page {duration(one.length / 1000)}</span>
            </li>
          ))}
        </ol>
      )}
    </>
  );
}
