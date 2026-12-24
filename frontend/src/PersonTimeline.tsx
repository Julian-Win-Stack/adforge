import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import {
  personActivity,
  type ActivityPerson,
  type ActivityRow,
  type ActivityShop,
} from "./activityApi";
import {
  ACTIVITY_REFRESH_MS,
  duration,
  fullTime,
  StepsStrip,
  timeOfDay,
  When,
} from "./activityParts";
import { ChatLink } from "./ChatLink";
import { recordingAddress } from "./RecordingPage";
import { sessionTitle } from "./sessionTitle";
import { OpenThread } from "./ShopThread";

// The rows "Main steps" leaves out.
const DETAIL_KINDS = new Set(["click", "typing", "chat_shown", "visit_started", "visit_ended"]);

// A gap this long or longer gets its own line between rows.
const GAP_LINE_SECONDS = 60;

/** The quiet line between two rows a minute or more apart, from how much of the gap the
 * page was on the person's screen; only the length when that is not known. */
export function gapLine(gap: { seconds: number; on_page_seconds: number | null }): string {
  const length = duration(gap.seconds);
  const onPage = gap.on_page_seconds;
  if (onPage === null) return length;
  if (onPage >= gap.seconds) return `${length} on the page`;
  if (onPage < gap.seconds / 10) return `${length} away`;
  return `${length}, ${duration(onPage)} of it on the page`;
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

function dayOf(at: string): string {
  return new Date(at).toDateString();
}

/** The rows "Main steps" shows: a hidden row's gap is added to the next row shown, so each
 * gap line still says how long it was since the row above it. */
function mainSteps(rows: ActivityRow[]): ActivityRow[] {
  const shown: ActivityRow[] = [];
  let carried: { seconds: number; on_page_seconds: number | null } | null = null;
  for (const one of rows) {
    if (DETAIL_KINDS.has(one.kind)) {
      if (shown.length > 0 && one.gap) carried = addGaps(carried, one.gap);
      continue;
    }
    const gap =
      shown.length === 0 ? null : carried && one.gap ? addGaps(carried, one.gap) : one.gap;
    shown.push({ ...one, gap });
    carried = null;
  }
  return shown;
}

function addGaps(
  a: { seconds: number; on_page_seconds: number | null } | null,
  b: { seconds: number; on_page_seconds: number | null },
) {
  if (a === null) return b;
  return {
    seconds: a.seconds + b.seconds,
    on_page_seconds:
      a.on_page_seconds === null || b.on_page_seconds === null
        ? null
        : a.on_page_seconds + b.on_page_seconds,
  };
}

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

/** Everything one account did in the app, newest at the bottom, on staff's Activity. */
export function PersonTimeline({
  id,
  back,
  onBack,
  onOpenChat,
}: {
  id: number;
  /** The words of the way back: "Back to Oakridge Boards". */
  back: string;
  onBack: () => void;
  onOpenChat: (sessionId: string) => void;
}) {
  const [person, setPerson] = useState<ActivityPerson | null>(null);
  const [rows, setRows] = useState<ActivityRow[] | null>(null);
  const [more, setMore] = useState(false);
  const [onlyMain, setOnlyMain] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  // What the next render does to the scroll: go to the newest row, or keep the rows in view
  // where they were after older ones were put above them.
  const scrollPlan = useRef<{ kind: "bottom" } | { kind: "keep"; fromBottom: number } | null>({
    kind: "bottom",
  });
  // Once older rows were loaded, a refresh keeps them above the newest page.
  const loadedEarlier = useRef(false);

  useEffect(() => {
    let stale = false;
    const load = () =>
      personActivity(id)
        .then((found) => {
          if (stale) return;
          const box = scroller.current;
          const atBottom = box === null || box.scrollHeight - box.scrollTop - box.clientHeight < 8;
          if (atBottom) scrollPlan.current = { kind: "bottom" };
          setPerson(found.person);
          if (loadedEarlier.current) {
            const from = found.rows[0]?.at;
            setRows((now) => [
              ...(now ?? []).filter((one) => from === undefined || one.at < from),
              ...found.rows,
            ]);
          } else {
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
  }, [id]);

  const shown = rows === null ? null : onlyMain ? mainSteps(rows) : rows;

  useLayoutEffect(() => {
    const box = scroller.current;
    const plan = scrollPlan.current;
    if (box === null || plan === null || shown === null) return;
    scrollPlan.current = null;
    box.scrollTop = plan.kind === "bottom" ? box.scrollHeight : box.scrollHeight - plan.fromBottom;
  });

  async function showEarlier() {
    if (rows === null || rows.length === 0 || loadingEarlier) return;
    setLoadingEarlier(true);
    try {
      const found = await personActivity(id, { before: rows[0].at });
      const box = scroller.current;
      if (box) scrollPlan.current = { kind: "keep", fromBottom: box.scrollHeight - box.scrollTop };
      setRows((now) => [...found.rows, ...(now ?? [])]);
      setMore(found.more);
      loadedEarlier.current = true;
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't load the earlier rows.");
    } finally {
      setLoadingEarlier(false);
    }
  }

  return (
    <section className="activity-timeline" aria-label={person?.email ?? "Their activity"}>
      <div className="activity-timeline-head">
        <button type="button" className="text-button activity-back tap-area" onClick={onBack}>
          {back}
        </button>
        {person && (
          <>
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
          </>
        )}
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
              aria-pressed={onlyMain === main}
              onClick={() => {
                scrollPlan.current = { kind: "bottom" };
                setOnlyMain(main);
              }}
            >
              {words}
            </button>
          ))}
        </div>
      </div>
      <div className="activity-rows" ref={scroller}>
        {more && (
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
        {shown !== null && shown.length === 0 && <p className="invite-dialog-text">Nothing yet.</p>}
        {shown !== null && shown.length > 0 && (
          <ol className="activity-row-list" aria-label="Timeline">
            {shown.map((one, index) => (
              <TimelineRow
                key={`${one.at} ${one.kind} ${index}`}
                person={id}
                row={one}
                newDay={index === 0 || dayOf(shown[index - 1].at) !== dayOf(one.at)}
                onOpenChat={onOpenChat}
              />
            ))}
          </ol>
        )}
        {error && (
          <p role="alert" className="activity-error">
            {error}
          </p>
        )}
      </div>
    </section>
  );
}

function TimelineRow({
  person,
  row,
  newDay,
  onOpenChat,
}: {
  /** The account whose timeline it is. */
  person: number;
  row: ActivityRow;
  newDay: boolean;
  onOpenChat: (sessionId: string) => void;
}) {
  const gap = row.gap;
  const longGap = gap !== null && gap.seconds >= GAP_LINE_SECONDS;
  const { recording } = row.details;
  const replay = row.kind === "visit_started" ? row.details.replay : undefined;
  const warn =
    row.kind === "failed_call" || row.kind === "video_failed" || row.kind === "problem_shown";
  const session = row.session;

  return (
    <>
      {longGap && <li className="activity-gap">{gapLine(gap)}</li>}
      {newDay && (
        <li className="activity-day">
          <h4>{dayHeading(row.at)}</h4>
        </li>
      )}
      <li className="activity-row" data-by={row.by} data-warn={warn || undefined}>
        <time className="activity-row-time" dateTime={row.at} title={fullTime(row.at)}>
          {timeOfDay(row.at)}
        </time>
        <div className="activity-row-words">
          <span className="activity-row-label">{row.label}</span>
          {row.text && <span className="activity-row-text">{row.text}</span>}
          {(session || typeof recording === "string" || typeof replay === "string") && (
            <span className="activity-row-links">
              {session && (
                <ChatLink id={session.id} onOpen={onOpenChat}>
                  {sessionTitle(session, { staff: true })}
                  {session.hidden && " (deleted)"}
                </ChatLink>
              )}
              {typeof recording === "string" && (
                <a
                  className="tap-area"
                  href={recordingAddress({ person, page: recording, at: row.at })}
                  target="_blank"
                  rel="noreferrer"
                >
                  Watch recording
                </a>
              )}
              {typeof replay === "string" && (
                <a className="tap-area" href={replay} target="_blank" rel="noreferrer">
                  Watch replay
                </a>
              )}
            </span>
          )}
        </div>
        {gap !== null && !longGap && gap.seconds >= 1 && (
          <span className="activity-row-gap">+{duration(gap.seconds)}</span>
        )}
      </li>
    </>
  );
}
