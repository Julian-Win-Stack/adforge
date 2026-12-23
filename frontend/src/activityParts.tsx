import type { ActivityPerson, ActivityStep } from "./activityApi";

// What staff's Activity tabs share: how a time and a length of time are said, and the steps.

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
  const date = new Date(at).toLocaleDateString("en-US", { month: "short", day: "numeric" });
  return `${date}, ${timeOfDay(at)}`;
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
  return <Steps steps={person.steps} stoppedAt={person.stopped_at} />;
}

export function Steps({
  steps,
  stoppedAt = null,
  of,
}: {
  steps: ActivityStep[];
  stoppedAt?: string | null;
  /** Whose steps they are, where the list alone doesn't say. */
  of?: string;
}) {
  return (
    <ol className="activity-steps" aria-label={of ? `Steps of ${of}` : "Steps"}>
      {steps.map((step) => (
        <StepChip key={step.key} step={step} stopped={step.key === stoppedAt} />
      ))}
    </ol>
  );
}

function StepChip({ step, stopped }: { step: ActivityStep; stopped: boolean }) {
  const state = step.at !== null ? "reached" : step.known ? "unreached" : "unknown";
  const title =
    step.at !== null
      ? fullTime(step.at)
      : step.known
        ? "Not reached"
        : "Not known: it may have happened before recording began";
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
