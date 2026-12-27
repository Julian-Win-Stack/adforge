import type { RowGroup, Sitting } from "./activityApi";
import type { Filters } from "./timelineRows";

const GROUPS: [RowGroup, string][] = [
  ["videos", "Videos"],
  ["presses", "Presses"],
  ["typing", "Typing"],
  ["looking", "Looking"],
  ["messages", "Messages"],
  ["app", "App"],
  ["money", "Money"],
  ["problems", "Problems"],
  ["staff", "Staff"],
  ["visitors", "Visitors"],
];

/** What to show of the timeline. An older server's answer, with no sittings, names no groups
 * and has only the choice between everything and the main steps. */
export function TimelineFilters({
  filters,
  onFilters,
  sittings,
  raw,
  onRaw,
}: {
  filters: Filters;
  onFilters: (next: Filters) => void;
  sittings: Sitting[] | null;
  /** Every stored row, none folded into another. */
  raw: boolean;
  onRaw: (raw: boolean) => void;
}) {
  const { hidden } = filters;
  const count = (group: RowGroup) =>
    (sittings ?? []).reduce((sum, one) => sum + one.counts[group], 0);
  const groups = GROUPS.map(([group, words]) => ({ group, words, many: count(group) })).filter(
    ({ many }) => many > 0,
  );

  function toggle(group: RowGroup, alone: boolean) {
    const next = new Set(alone ? groups.map((one) => one.group) : hidden);
    if (!next.delete(group)) next.add(group);
    onFilters({ ...filters, hidden: next });
  }

  return (
    <div className="activity-filters">
      <div className="activity-filter-line">
        <div className="activity-filter" role="group" aria-label="Rows">
          {(
            [
              [false, "Everything"],
              [true, "Main steps"],
            ] as const
          ).map(([main, words]) => (
            <button
              key={words}
              type="button"
              className="activity-filter-choice tap-area"
              aria-pressed={filters.mainOnly === main}
              onClick={() => onFilters({ ...filters, mainOnly: main })}
            >
              {words}
            </button>
          ))}
        </div>
        {sittings && (
          <>
            <input
              type="search"
              className="shops-search activity-search"
              aria-label="Search the timeline"
              placeholder="Search the rows"
              value={filters.search}
              onChange={(event) => onFilters({ ...filters, search: event.target.value })}
            />
            <div className="activity-filter" role="group" aria-label="Ways to look">
              <button
                type="button"
                className="activity-filter-choice tap-area"
                aria-pressed={filters.problemsOnly}
                onClick={() => onFilters({ ...filters, problemsOnly: !filters.problemsOnly })}
              >
                Problems only
              </button>
              <button
                type="button"
                className="activity-filter-choice tap-area"
                aria-pressed={raw}
                title="Every stored row, none folded into another"
                onClick={() => onRaw(!raw)}
              >
                Raw rows
              </button>
            </div>
          </>
        )}
      </div>
      {groups.length > 0 && (
        <div className="activity-groups" role="group" aria-label="Kinds of rows">
          {groups.map(({ group, words, many }) => (
            <button
              key={group}
              type="button"
              className="activity-group tap-area"
              aria-pressed={!hidden.has(group)}
              title="Press to show or hide. Shift-press for only this."
              onClick={(event) => toggle(group, event.shiftKey)}
            >
              {words} {/* The counts are of folded rows. */}
              {!raw && <span>{many}</span>}
            </button>
          ))}
          {hidden.size > 0 && (
            <button
              type="button"
              className="activity-group-all tap-area"
              onClick={() => onFilters({ ...filters, hidden: new Set() })}
            >
              Show all
            </button>
          )}
        </div>
      )}
    </div>
  );
}
