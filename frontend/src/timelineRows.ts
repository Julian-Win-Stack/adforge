// Which rows of a timeline show, and how they sit in its sittings (PersonTimeline.tsx).
import type { ActivityRow, RowGroup, Sitting } from "./activityApi";

type Gap = NonNullable<ActivityRow["gap"]>;

// The rows "Main steps" leaves out when the server doesn't say (an older one, in a deploy).
const DETAIL_KINDS = new Set(["click", "typing", "chat_shown", "visit_started", "visit_ended"]);
const PROBLEM_KINDS = new Set(["failed_call", "video_failed", "problem_shown"]);

export function isMainStep(row: ActivityRow): boolean {
  return row.main_step ?? !DETAIL_KINDS.has(row.kind);
}

export function isProblem(row: ActivityRow): boolean {
  return row.warn ?? PROBLEM_KINDS.has(row.kind);
}

/** What the reader asked to see. */
export type Filters = {
  mainOnly: boolean;
  problemsOnly: boolean;
  hidden: ReadonlySet<RowGroup>;
  search: string;
};

/** Whether the reader looks for something, so every sitting is gone through for it. */
export function isFinding({ problemsOnly, search }: Filters): boolean {
  return problemsOnly || search.trim() !== "";
}

export function fits(row: ActivityRow, filters: Filters): boolean {
  if (filters.mainOnly && !isMainStep(row)) return false;
  if (filters.problemsOnly && !isProblem(row)) return false;
  if (row.group && filters.hidden.has(row.group)) return false;
  const words = filters.search.trim().toLowerCase();
  return words === "" || says(row, words);
}

function says(row: ActivityRow, words: string): boolean {
  return (
    row.label.toLowerCase().includes(words) ||
    (row.text ?? "").toLowerCase().includes(words) ||
    (row.folded ?? []).some((one) => says(one, words))
  );
}

/** The rows that fit: a hidden row's gap is added to the next row shown, so each gap line
 * still says how long it was since the row above it. The first one shown has none. */
export function narrowed(rows: ActivityRow[], filters: Filters): ActivityRow[] {
  const shown: ActivityRow[] = [];
  let carried: Gap | null = null;
  for (const one of rows) {
    if (!fits(one, filters)) {
      if (shown.length > 0 && one.gap) carried = added(added(carried, one.gap), lasted(one));
      continue;
    }
    const gap = shown.length === 0 ? null : carried && one.gap ? added(carried, one.gap) : one.gap;
    shown.push({ ...one, gap });
    carried = null;
  }
  return shown;
}

/** How long a folded row itself went on: the next row's gap counts from its end. */
function lasted(row: ActivityRow): Gap {
  const seconds = row.over_seconds ?? 0;
  return { seconds, on_page_seconds: row.kind === "away" ? 0 : seconds };
}

function added(a: Gap | null, b: Gap): Gap {
  if (a === null) return b;
  return {
    seconds: a.seconds + b.seconds,
    on_page_seconds:
      a.on_page_seconds === null || b.on_page_seconds === null
        ? null
        : a.on_page_seconds + b.on_page_seconds,
  };
}

/** Each row's key, the same at every ask: its id, or for an older server its time and kind,
 * numbered where two share both. */
export function rowKeys(rows: ActivityRow[]): string[] {
  const seen = new Map<string, number>();
  return rows.map((row) => {
    if (row.id) return row.id;
    const name = `${row.at} ${row.kind}`;
    const times = seen.get(name) ?? 0;
    seen.set(name, times + 1);
    return `${name} ${times}`;
  });
}

/** The loaded rows of each sitting. One that names no sitting listed goes in the newest, so
 * none is lost. */
export function bySitting(rows: ActivityRow[], sittings: Sitting[]): Map<number, ActivityRow[]> {
  const found = new Map<number, ActivityRow[]>(sittings.map((one) => [one.number, []]));
  const newest = sittings[sittings.length - 1].number;
  for (const row of rows) {
    (found.get(row.sitting ?? newest) ?? found.get(newest)!).push(row);
  }
  return found;
}

/** Whether older rows of this sitting may still be on the server: not once a row as old as
 * its start is here, except for the first sitting, which also holds what came before it. */
export function mayHaveMore(sitting: Sitting, rows: ActivityRow[], more: boolean): boolean {
  if (!more || rows.length === 0) return more;
  const [oldest] = rows;
  if ((oldest.sitting ?? 0) < sitting.number) return false;
  return sitting.number === 1 || Date.parse(oldest.at) > Date.parse(sitting.start);
}
