import type { ActivityPerson, ActivityStep } from "./activityApi";

// What staff's Activity shares: how a time and a length of time are said, and the steps.

// While the dialog is open it asks again this often, so staff can follow someone live.
export const ACTIVITY_REFRESH_MS = 30_000;

/** A length of time in up to two units: "49 s", "2 min 10 s", "3 h 12 min", "2 d 4 h". */
export function duration(seconds: number): string {
  const whole = Math.max(0, Math.round(seconds));
  if (whole < 60) return `${whole} s`;
  const units: [number, string][] = [
    [86_400, "d"],
    [3_600, "h"],
    [60, "min"],
    [1, "s"],
  ];
  const first = units.findIndex(([size]) => whole >= size);
  const [size, name] = units[first];
  const [nextSize, nextName] = units[first + 1];
  const big = Math.floor(whole / size);
  const small = Math.floor((whole % size) / nextSize);
  return small > 0 ? `${big} ${name} ${small} ${nextName}` : `${big} ${name}`;
}

/** The time a step took, in its largest unit: "49 s", "12 min", "2 d". */
export function shortDuration(seconds: number): string {
  return duration(seconds).split(" ").slice(0, 2).join(" ");
}

// Intl puts a narrow space before AM and PM; the page reads plain ones.
const plain = (words: string) => words.replace(/[\u202f\u00a0]/g, " ");

/** A row's time with seconds, in the viewer's own time zone: "1:57:09 PM". */
export function timeOfDay(at: string): string {
  return plain(
    new Date(at).toLocaleTimeString("en-US", {
      hour: "numeric",
      minute: "2-digit",
      second: "2-digit",
    }),
  );
}

/** The full date and time, for a `title`. */
export function fullTime(at: string): string {
  return plain(
    new Date(at).toLocaleString("en-US", {
      weekday: "short",
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
      second: "2-digit",
      timeZoneName: "short",
    }),
  );
}

/** A date and time with seconds, for tables and lists: "Dec 15, 9:50:00 PM". */
export function dateTime(at: string): string {
  return `${shortDay(at)}, ${timeOfDay(at)}`;
}

/** A day without its weekday: "Dec 15". */
export function shortDay(at: string): string {
  return new Date(at).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

/** The heading that starts a day on the timeline: "Tue Dec 15". */
export function dayHeading(at: string): string {
  const parts = new Intl.DateTimeFormat("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
  }).formatToParts(new Date(at));
  const part = (type: string) => parts.find((one) => one.type === type)?.value ?? "";
  return `${part("weekday")} ${part("month")} ${part("day")}`;
}

export function sameDay(a: string, b: string): boolean {
  return new Date(a).toDateString() === new Date(b).toDateString();
}

/** The day, and the time to the second: "Tue Dec 29, 11:57:21 AM". */
export function exactTime(at: string): string {
  return `${dayHeading(at)}, ${timeOfDay(at)}`;
}

/** The day as `exactTime` says it, "Today" for today. */
export function dayOrToday(at: string): string {
  return sameDay(at, new Date().toISOString()) ? "Today" : dayHeading(at);
}

/** `exactTime` with the zone it is told in: "Tue Dec 29, 11:57:21 AM PST". */
export function exactTimeInZone(at: string): string {
  const parts = new Intl.DateTimeFormat("en-US", { timeZoneName: "short" }).formatToParts(
    new Date(at),
  );
  const zone = parts.find((one) => one.type === "timeZoneName")?.value ?? "";
  return `${exactTime(at)} ${zone}`.trimEnd();
}

/** A video's second as a player shows it: "0:12". */
export function clock(seconds: number): string {
  const whole = Math.floor(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

/** A date and time without seconds: "Dec 15, 9:50 PM"; on the same day as `after`, only the
 * time. */
export function dayAndMinute(at: string, after: string | null = null): string {
  const when = new Date(at);
  const time = plain(when.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }));
  if (after !== null && new Date(after).toDateString() === when.toDateString()) return time;
  return `${shortDay(at)}, ${time}`;
}

/** When someone was last seen, as a row says it: "3 h ago". */
export function seenAgo(at: string, now: number = Date.now()): string {
  const seconds = Math.max(0, Math.floor((now - new Date(at).getTime()) / 1000));
  if (seconds < 60) return "just now";
  return `${shortDuration(seconds)} ago`;
}

/** The main steps as small chips: a reached one filled with the time it took, an
 * unreached one grey, one that may have happened before recording began "?". */
export function StepsStrip({ person }: { person: ActivityPerson }) {
  return (
    <ol className="activity-steps" aria-label="Steps">
      {person.steps.map((step) => (
        <StepChip key={step.key} step={step} stopped={step.key === person.stopped_at} />
      ))}
    </ol>
  );
}

const stateOf = (step: ActivityStep) =>
  step.at !== null ? "reached" : step.known ? "unreached" : "unknown";

function stepTitle(step: ActivityStep): string {
  if (step.at !== null) return fullTime(step.at);
  return step.known ? "Not reached" : "Not known: it may have happened before recording began";
}

/** The same steps as one thin line, for a row of the Shops list. */
export function StepsTrack({
  steps,
  stoppedAt,
}: {
  steps: ActivityStep[];
  stoppedAt: string | null;
}) {
  const reached = steps.filter((step) => step.at !== null).length;
  return (
    <span className="shops-track" role="img" aria-label={`${reached} of ${steps.length} steps`}>
      {steps.map((step) => (
        <span
          key={step.key}
          className="shops-track-step"
          data-state={stateOf(step)}
          data-stopped={step.key === stoppedAt || undefined}
          title={`${step.label}: ${stepTitle(step)}`}
        />
      ))}
    </span>
  );
}

function StepChip({ step, stopped }: { step: ActivityStep; stopped: boolean }) {
  const state = stateOf(step);
  const title = stepTitle(step);
  return (
    <li
      className="activity-step"
      data-state={state}
      data-stopped={stopped || undefined}
      title={title}
    >
      <span className="activity-step-label">{step.label}</span>
      <span className="activity-step-took">
        {state === "unknown"
          ? "?"
          : step.took_seconds !== null && step.at !== null
            ? shortDuration(step.took_seconds)
            : ""}
      </span>
    </li>
  );
}

export function When({ at, words }: { at: string; words?: string }) {
  return (
    <time dateTime={at} title={fullTime(at)}>
      {words ?? dateTime(at)}
    </time>
  );
}
