import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import {
  activityJsonAddress,
  activityText,
  personActivity,
  type ActivityPerson,
  type ActivityRow,
  type ActivityShop,
  type ActivityVideo,
  type RowGroup,
  type Sitting,
} from "./activityApi";
import { ACTIVITY_REFRESH_MS, StepsStrip, When } from "./activityParts";
import { CopyText } from "./CopyText";
import { OpenThread } from "./ShopThread";
import { TimelineFilters } from "./TimelineFilters";
import { TimelineRows } from "./TimelineRow";
import {
  bySitting,
  isFinding,
  isProblem,
  mayHaveMore,
  narrowed,
  type Filters,
} from "./timelineRows";
import { TimelineSitting } from "./TimelineSitting";
import { TimelineNotes, VideoLines } from "./TimelineSummary";

/** Where Julian wrote to a shop: "You wrote to hello@shop.com · Instantly". */
function WroteTo({ shop }: { shop: ActivityShop }) {
  return (
    <>
      {shop.thread && (
        <span>
          You wrote to {shop.thread.wrote_to} · {shop.thread.from}
        </span>
      )}
      {shop.switched_off && <span>link switched off</span>}
    </>
  );
}

/** What the server says of the whole history, beside the rows. */
type Story = {
  person: ActivityPerson;
  videos: ActivityVideo[];
  notes: string[];
  /** Null from an older server, while a deploy goes on: the rows then stand in one list. */
  sittings: Sitting[] | null;
};

const NO_FILTERS: Filters = {
  mainOnly: false,
  problemsOnly: false,
  hidden: new Set<RowGroup>(),
  search: "",
};

/** What the next render does to the scroll: go to the newest row, or keep what is at the top
 * of the view where it is. */
type ScrollPlan = { kind: "bottom" } | { kind: "keep"; piece: Element; top: number };

/** The box whose scroll moves the rows: their own, or on a narrow screen the whole page's. */
function scrollBox(rows: HTMLElement | null): HTMLElement | null {
  if (rows === null) return null;
  return getComputedStyle(rows).overflowY === "auto" ? rows : rows.parentElement!.parentElement;
}

/** The first row or sitting still in view, to hold in its place. */
function keptPiece(box: HTMLElement): ScrollPlan | null {
  const top = box.getBoundingClientRect().top;
  const pieces = box.querySelectorAll(".activity-row, .activity-sitting-about");
  const piece = [...pieces].find((one) => one.getBoundingClientRect().bottom > top);
  return piece ? { kind: "keep", piece, top: piece.getBoundingClientRect().top } : null;
}

/** The sitting a moment is in: the last one begun by then. */
function sittingAt(sittings: Sitting[], at: string): Sitting | undefined {
  return sittings.filter((one) => Date.parse(one.start) <= Date.parse(at)).at(-1);
}

/** The first row shown from a moment on. */
function rowFrom(box: HTMLElement, at: string): Element | null {
  const times = [...box.querySelectorAll<HTMLTimeElement>("time.activity-row-time")];
  const time = times.find((one) => Date.parse(one.dateTime) >= Date.parse(at));
  return time?.closest(".activity-row") ?? null;
}

/** Everything one account did in the app, on staff's Activity: each video and what can't be
 * told, then its sittings with their rows, newest at the bottom. */
export function PersonTimeline({
  id,
  at,
  back,
  onBack,
  onOpenChat,
}: {
  id: number;
  /** The moment to open on; without it, the newest row. */
  at?: string;
  /** The words of the way back: "Back to Oakridge Boards". */
  back: string;
  onBack: () => void;
  onOpenChat: (sessionId: string) => void;
}) {
  const [story, setStory] = useState<Story | null>(null);
  const [rows, setRows] = useState<ActivityRow[] | null>(null);
  const [more, setMore] = useState(false);
  const [raw, setRaw] = useState(false);
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [error, setError] = useState<string | null>(null);
  // "Show earlier" was pressed and its rows are on their way.
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  // The sittings the reader sees open, and those closed while looking for something, when
  // every sitting with a find is open.
  const [opened, setOpened] = useState<ReadonlySet<number>>(new Set());
  const [closedFinds, setClosedFinds] = useState<ReadonlySet<number>>(new Set());
  const rowsBox = useRef<HTMLDivElement>(null);
  const scrollPlan = useRef<ScrollPlan | null>(null);
  // Once there are rows, a refresh keeps the older ones above the newest page.
  const hasRows = useRef(false);
  // The newest sitting seen: a newer one opens by itself, once.
  const newestSeen = useRef(0);
  // The moment to scroll to, until its rows are there.
  const goTo = useRef(at ?? null);
  // Marks this timeline, asked for this way (raw or not), so an answer to the one before it
  // is dropped; and the one older rows are on their way for.
  const asking = useRef({});
  const earlierFor = useRef<object | null>(null);

  useEffect(() => {
    let stale = false;
    asking.current = {};
    const load = () =>
      personActivity(id, { raw })
        .then((found) => {
          if (stale) return;
          const box = scrollBox(rowsBox.current);
          const ownBox = box === rowsBox.current;
          const room = box === null ? 0 : box.scrollHeight - box.clientHeight;
          const atBottom = box !== null && room - box.scrollTop < 8 && (ownBox || room > 8);
          if (box) scrollPlan.current = atBottom ? { kind: "bottom" } : keptPiece(box);
          const sittings = found.sittings ?? null;
          setStory({
            person: found.person,
            videos: found.videos ?? [],
            notes: found.notes ?? [],
            sittings,
          });
          const newest = sittings?.at(-1)?.number ?? 0;
          if (newest > newestSeen.current) {
            const asked = goTo.current === null ? null : sittingAt(sittings!, goTo.current);
            const shown = asked?.number ?? newest;
            newestSeen.current = newest;
            setOpened((now) => new Set(now).add(shown));
          }
          setError(null);
          if (hasRows.current) {
            const from = found.rows[0]?.at;
            setRows((now) => [
              ...(now ?? []).filter((one) => from === undefined || one.at < from),
              ...found.rows,
            ]);
          } else {
            hasRows.current = true;
            setRows(found.rows);
            setMore(found.more);
          }
        })
        .catch((e: unknown) => {
          if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load their activity.");
        });
    void load();
    const timer = window.setInterval(() => void load(), ACTIVITY_REFRESH_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [id, raw]);

  useLayoutEffect(() => {
    const box = scrollBox(rowsBox.current);
    const plan = scrollPlan.current;
    if (box === null || rows === null) return;
    if (goTo.current !== null && story !== null) {
      const sitting = sittingAt(story.sittings ?? [], goTo.current);
      if (sitting && mayHaveMore(sitting, rows, more) && error === null) return;
      const row = rowFrom(box, goTo.current);
      goTo.current = null;
      if (row !== null) {
        scrollPlan.current = null;
        // Its sitting's heading stays over the rows.
        const heading = row.closest(".activity-sitting")?.querySelector("h4")?.clientHeight ?? 0;
        box.scrollTop +=
          row.getBoundingClientRect().top - box.getBoundingClientRect().top - heading;
        return;
      }
    }
    if (plan === null) return;
    scrollPlan.current = null;
    if (plan.kind === "bottom") box.scrollTop = box.scrollHeight;
    else if (plan.piece.isConnected) {
      box.scrollTop += plan.piece.getBoundingClientRect().top - plan.top;
    }
  });

  function loadEarlier(): Promise<void> {
    const mine = asking.current;
    if (rows === null || rows.length === 0 || earlierFor.current === mine) return Promise.resolve();
    earlierFor.current = mine;
    return personActivity(id, { before: rows[0].at, raw })
      .then((found) => {
        if (asking.current !== mine) return;
        earlierFor.current = null;
        const box = scrollBox(rowsBox.current);
        if (box) scrollPlan.current = keptPiece(box);
        setRows((now) => [...found.rows, ...(now ?? [])]);
        setMore(found.more);
      })
      .catch((e: unknown) => {
        if (asking.current !== mine) return;
        earlierFor.current = null;
        setError(e instanceof ApiError ? e.message : "Couldn't load the earlier rows.");
      });
  }

  async function showEarlier() {
    setLoadingEarlier(true);
    await loadEarlier();
    setLoadingEarlier(false);
  }

  const finding = isFinding(filters);
  const isOpen = (one: number) => (finding ? !closedFinds.has(one) : opened.has(one));
  const sittings = story?.sittings?.length ? story.sittings : null;
  const lacksRows = (one: Sitting) => mayHaveMore(one, rows ?? [], more);

  // A sitting opened before its rows came, and a look for something, bring the older rows by
  // themselves, a page at a time.
  const wantsEarlier =
    sittings !== null &&
    rows !== null &&
    more &&
    error === null &&
    (finding || sittings.some((one) => opened.has(one.number) && lacksRows(one)));
  useEffect(() => {
    if (wantsEarlier) void loadEarlier();
  });

  function toggle(one: number) {
    const flipped = (now: ReadonlySet<number>) => {
      const next = new Set(now);
      if (!next.delete(one)) next.add(one);
      return next;
    };
    if (finding) setClosedFinds(flipped);
    else setOpened(flipped);
  }

  function filter(next: Filters) {
    const box = scrollBox(rowsBox.current);
    if (box !== null && box === rowsBox.current) scrollPlan.current = { kind: "bottom" };
    if (!isFinding(next)) setClosedFinds(new Set());
    setFilters(next);
  }

  function askRaw(next: boolean) {
    scrollPlan.current = null;
    hasRows.current = false;
    setRows(null);
    setMore(false);
    setRaw(next);
  }

  const person = story?.person ?? null;
  const shown = rows === null ? null : narrowed(rows, filters);
  return (
    <section
      className="activity-timeline activity-whole"
      aria-label={person?.email ?? "Their activity"}
    >
      <div className="activity-whole-top">
        <button type="button" className="text-button activity-back tap-area" onClick={onBack}>
          {back}
        </button>
        {sittings && (
          <span className="activity-whole-copy">
            <CopyText words="Copy as text" text={() => activityText(id, raw)} />
            <a
              className="text-button tap-area"
              href={activityJsonAddress(id, raw)}
              target="_blank"
              rel="noreferrer"
            >
              Open JSON
            </a>
          </span>
        )}
      </div>
      <div className="activity-story">
        {story && (
          <>
            <PersonHead person={story.person} />
            <VideoLines videos={story.videos} onOpenChat={onOpenChat} />
            <TimelineNotes notes={story.notes} />
          </>
        )}
      </div>
      <div className="activity-happened">
        <TimelineFilters
          filters={filters}
          onFilters={filter}
          sittings={sittings}
          raw={raw}
          onRaw={askRaw}
        />
        <div className="activity-rows" ref={rowsBox}>
          {more && sittings === null && (
            <button
              type="button"
              className="text-button activity-earlier tap-area"
              disabled={loadingEarlier}
              onClick={() => void showEarlier()}
            >
              Show earlier
            </button>
          )}
          {shown === null && !error && (
            <p className="invite-dialog-text" role="status">
              Getting their activity...
            </p>
          )}
          {finding && wantsEarlier && (
            <p className="activity-quiet" role="status">
              Looking through the earlier rows...
            </p>
          )}
          {shown !== null &&
            shown.length === 0 &&
            (sittings === null || (finding && !wantsEarlier)) && (
              <p className="invite-dialog-text">{finding ? "Nothing fits." : "Nothing yet."}</p>
            )}
          {shown !== null && sittings === null && shown.length > 0 && (
            <TimelineRows label="Timeline" rows={shown} person={id} onOpenChat={onOpenChat} />
          )}
          {rows !== null &&
            sittings !== null &&
            [...bySitting(rows, sittings)].map(([number, all], index) => {
              const fitting = narrowed(all, filters);
              if (finding && fitting.length === 0) return null;
              return (
                <TimelineSitting
                  key={number}
                  person={id}
                  sitting={sittings[index]}
                  before={finding ? undefined : sittings[index - 1]}
                  rows={fitting}
                  open={isOpen(number)}
                  loading={!finding && error === null && lacksRows(sittings[index])}
                  // Its group counts miss a play that never started, which is a video's row.
                  problems={
                    raw || lacksRows(sittings[index])
                      ? sittings[index].counts.problems
                      : all.filter(isProblem).length
                  }
                  onToggle={() => toggle(number)}
                  onOpenChat={onOpenChat}
                />
              );
            })}
          {error && (
            <p role="alert" className="activity-error">
              {error}
            </p>
          )}
        </div>
      </div>
    </section>
  );
}

/** Who it is, where Julian wrote to them, and the steps they reached. */
function PersonHead({ person }: { person: ActivityPerson }) {
  return (
    <div className="activity-timeline-head">
      <h3 className="activity-timeline-email">
        {person.shop ? `${person.shop.name}, ${person.email}` : person.email}
      </h3>
      <p className="activity-person-facts">
        {person.joined_at && (
          <span>
            Joined <When at={person.joined_at} />
          </span>
        )}
        {person.joined_by && <span> by {person.joined_by}</span>}
      </p>
      {person.shop && (
        <p className="activity-person-facts">
          <WroteTo shop={person.shop} />
          <OpenThread shop={person.shop.name} url={person.shop.thread?.url ?? null} />
        </p>
      )}
      <StepsStrip person={person} />
    </div>
  );
}
