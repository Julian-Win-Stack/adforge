import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import {
  activityLinks,
  listActivity,
  markMine,
  personActivity,
  type ActivityLinks,
  type ActivityList,
  type ActivityPerson,
  type ActivityRow,
  type ActivityShop,
  type SharedLinkRow,
  type SharedVideoActivity,
} from "./activityApi";
import {
  ACTIVITY_REFRESH_MS,
  duration,
  fullTime,
  seenAgo,
  Steps,
  StepsStrip,
  timeOfDay,
  When,
} from "./activityParts";
import { ChatLink } from "./ChatLink";
import { FeedbackTab } from "./Feedback";
import { CloseIcon } from "./icons";
import { ReplyPile } from "./ReplyPile";
import { sessionTitle } from "./sessionTitle";
import { OpenThread } from "./ShopThread";

/** Where Activity opens: an address gives `/activity`, or `/activity/<user id>` on that person;
 * the way back from a chat gives the tab too. */
export type ActivityLink = { person: number | null; tab?: Tab };

export function activityInPath(): ActivityLink | null {
  const found = window.location.pathname.match(/^\/activity(?:\/(\d+))?\/?$/);
  return found ? { person: found[1] ? Number(found[1]) : null } : null;
}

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

/** A video's second as a player shows it: "0:12". */
function clock(seconds: number): string {
  const whole = Math.floor(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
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

/** One row of People: the person, or the shop by name when it has its own link. */
function PersonFacts({ person }: { person: ActivityPerson }) {
  const shop = person.shop;
  return (
    <>
      <span className="activity-person-line" data-shop={shop ? true : undefined}>
        {shop && <strong className="activity-shop-name">{shop.name}</strong>}
        {person.id === null ? (
          person.link !== null && <span className="activity-not-started">not started yet</span>
        ) : (
          <span className="activity-email">{person.email}</span>
        )}
        {person.on_now && (
          <span className="activity-on-now">
            <span className="activity-on-now-dot" aria-hidden="true" />
            on now
          </span>
        )}
      </span>
      <span className="activity-person-facts">
        {shop && <WroteTo shop={shop} />}
        {person.last_seen_at && (
          <When at={person.last_seen_at} words={seenAgo(person.last_seen_at)} />
        )}
        {person.device && <span>{person.device}</span>}
      </span>
      {person.steps.length > 0 && <StepsStrip person={person} />}
    </>
  );
}

type Tab = "people" | "feedback" | "links";

const TABS: [Tab, string][] = [
  ["people", "People"],
  ["feedback", "Feedback"],
  ["links", "Links"],
];

/** Staff only (spec #1766): every account that is not staff with the steps it reached, one
 * person's timeline of everything they did, what shops answered under their videos, and the
 * sign-up links and shared videos. */
export function ActivityDialog({
  personId = null,
  startTab = "people",
  onClose,
  onOpenChat,
}: {
  /** The person to open on, as `/activity/<user id>` gives it. */
  personId?: number | null;
  startTab?: Tab;
  onClose: () => void;
  /** `at` is where Activity stood, for the way back from the chat. */
  onOpenChat: (sessionId: string, at: ActivityLink) => void;
}) {
  const [tab, setTab] = useState<Tab>(startTab);
  const [list, setList] = useState<ActivityList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<number | null>(personId);
  // Counts up to ask again at once, as after a reply was moved to another pile.
  const [asked, setAsked] = useState(0);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    return () => before?.focus();
  }, []);

  useEffect(() => {
    let stale = false;
    const load = () =>
      listActivity()
        .then((found) => {
          if (!stale) setList(found);
        })
        .catch((e: unknown) => {
          if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load Activity.");
        });
    void load();
    const timer = window.setInterval(() => void load(), ACTIVITY_REFRESH_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [asked]);

  function openChat(sessionId: string) {
    onClose();
    onOpenChat(sessionId, { person: picked, tab });
  }

  return (
    <div className="dialog-backdrop" onMouseDown={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Activity"
        className="invite-dialog activity-dialog"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            onClose();
          }
        }}
      >
        <div className="invite-dialog-head">
          <h2>Activity</h2>
          <button
            type="button"
            className="icon-button tap-area"
            aria-label="Close"
            onClick={onClose}
          >
            <CloseIcon size={14} />
          </button>
        </div>
        <div className="activity-tabs" role="tablist" aria-label="Activity views">
          {TABS.map(([one, words]) => (
            <button
              key={one}
              type="button"
              role="tab"
              className="activity-tab tap-area"
              aria-selected={tab === one}
              onClick={() => setTab(one)}
            >
              {words}
            </button>
          ))}
        </div>
        {error && (
          <p role="alert" className="activity-error">
            {error}
          </p>
        )}
        {tab === "people" ? (
          <div className="activity-body" data-picked={picked !== null || undefined}>
            <PeopleList
              list={list}
              picked={picked}
              onPick={setPicked}
              onMoved={() => setAsked((times) => times + 1)}
            />
            {picked !== null && (
              <PersonTimeline
                key={picked}
                id={picked}
                fallback={list?.people.find((one) => one.id === picked) ?? null}
                onBack={() => setPicked(null)}
                onOpenChat={openChat}
              />
            )}
          </div>
        ) : tab === "feedback" ? (
          <FeedbackTab
            onOpenChat={openChat}
            onOpenPerson={(id) => {
              setPicked(id);
              setTab("people");
            }}
          />
        ) : (
          <LinksTab />
        )}
      </div>
    </div>
  );
}

function PeopleList({
  list,
  picked,
  onPick,
  onMoved,
}: {
  list: ActivityList | null;
  picked: number | null;
  onPick: (id: number) => void;
  onMoved: () => void;
}) {
  if (list === null) {
    return (
      <div className="activity-people">
        <p className="invite-dialog-text" role="status">
          Getting the accounts...
        </p>
      </div>
    );
  }
  const from = new Date(list.recorded_from).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
  return (
    <div className="activity-people">
      <p className="activity-quiet">
        Visits, clicks, plays, downloads, offer views and link opens are recorded from{" "}
        <When at={list.recorded_from} words={from} />. Before that, only what the app already saved
        is shown.
      </p>
      {list.people.length === 0 ? (
        <p className="invite-dialog-text">No one has made an account yet.</p>
      ) : (
        <ul className="activity-people-list">
          {list.people.map((person) => (
            <PersonRow
              key={person.id ?? (person.link ? `link-${person.link}` : `thread-${person.thread}`)}
              person={person}
              picked={picked}
              onPick={onPick}
              onMoved={onMoved}
            />
          ))}
        </ul>
      )}
      {list.not_confirmed.length > 0 && (
        <section className="activity-waiting" aria-label="Signed up, email not confirmed">
          <h3>Signed up, email not confirmed</h3>
          <ul>
            {list.not_confirmed.map((one) => (
              <li key={`${one.email} ${one.at}`}>
                <span className="activity-email">{one.email}</span> <When at={one.at} />
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

/** A press opens the person's timeline; a shop with no account yet has none to open. */
function PersonRow({
  person,
  picked,
  onPick,
  onMoved,
}: {
  person: ActivityPerson;
  picked: number | null;
  onPick: (id: number) => void;
  onMoved: () => void;
}) {
  const { id, shop } = person;
  return (
    <li className="activity-person-item">
      {id === null ? (
        <div className="activity-person">
          <PersonFacts person={person} />
        </div>
      ) : (
        <button
          type="button"
          className="activity-person"
          aria-label={shop ? `${shop.name}, ${person.email}` : person.email}
          aria-current={id === picked || undefined}
          onClick={() => onPick(id)}
        >
          <PersonFacts person={person} />
        </button>
      )}
      {shop && <OpenThread shop={shop.name} url={shop.thread?.url ?? null} />}
      {shop?.thread?.reply && (
        <ReplyPile
          key={shop.thread.reply.id}
          shop={shop.name}
          reply={shop.thread.reply}
          neverWrite={shop.thread.never_write}
          onMoved={onMoved}
        />
      )}
      {shop?.thread?.letter && (
        <p className="activity-letter">
          Answered {shop.thread.letter.letter}, <When at={shop.thread.letter.at} />:{" "}
          <strong>“{shop.thread.letter.says}”</strong>
        </p>
      )}
    </li>
  );
}

function PersonTimeline({
  id,
  fallback,
  onBack,
  onOpenChat,
}: {
  id: number;
  fallback: ActivityPerson | null;
  onBack: () => void;
  onOpenChat: (sessionId: string) => void;
}) {
  const [person, setPerson] = useState<ActivityPerson | null>(fallback);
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
          Back to people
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
  row,
  newDay,
  onOpenChat,
}: {
  row: ActivityRow;
  newDay: boolean;
  onOpenChat: (sessionId: string) => void;
}) {
  const gap = row.gap;
  const longGap = gap !== null && gap.seconds >= GAP_LINE_SECONDS;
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
          {(session || typeof replay === "string") && (
            <span className="activity-row-links">
              {session && (
                <ChatLink id={session.id} onOpen={onOpenChat}>
                  {sessionTitle(session, { staff: true })}
                  {session.hidden && " (deleted)"}
                </ChatLink>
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

/** How many saw the question under a video. Viewers from before that was recorded may have. */
function sawQuestion({ saw_question: saw, people_steps: people }: SharedVideoActivity): string {
  if (saw === null) return "";
  const unsure = people.some(({ steps }) =>
    steps.some((step) => step.key === "saw_question" && !step.known),
  );
  if (!unsure) return String(saw);
  return saw === 0 ? "?" : `${saw} or more`;
}

function LinksTab() {
  const [links, setLinks] = useState<ActivityLinks | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  // Bumped after This was me or Undo, to read the links again.
  const [marked, setMarked] = useState(0);

  useEffect(() => {
    let stale = false;
    const load = () =>
      activityLinks()
        .then((found) => {
          if (!stale) setLinks(found);
        })
        .catch((e: unknown) => {
          if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load the links.");
        });
    void load();
    const timer = window.setInterval(() => void load(), ACTIVITY_REFRESH_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [marked]);

  const toggle = (key: string) => setOpen((now) => (now === key ? null : key));
  const mark = (one: SharedLinkRow) =>
    markMine(one.id, !one.mine)
      .then(() => setMarked((now) => now + 1))
      .catch((e: unknown) =>
        setError(e instanceof ApiError ? e.message : "Couldn't mark the row."),
      );

  if (error) {
    return (
      <p role="alert" className="activity-error">
        {error}
      </p>
    );
  }
  if (links === null) {
    return (
      <p className="invite-dialog-text" role="status">
        Getting the links...
      </p>
    );
  }
  return (
    <div className="activity-links">
      <h3>Sign-up links</h3>
      <div className="activity-table-scroll">
        <table className="activity-table" aria-label="Sign-up links">
          <thead>
            <tr>
              <th>Kind</th>
              <th>Email</th>
              <th>Made</th>
              <th>Opens</th>
              <th>Last opened</th>
              <th>Accounts made</th>
            </tr>
          </thead>
          {links.sign_up_links.map((link, index) => {
            const key = `link ${index}`;
            return (
              <tbody key={key}>
                <tr className="activity-table-row" onClick={() => toggle(key)}>
                  <td>
                    <button
                      type="button"
                      className="activity-unfold tap-area"
                      aria-expanded={open === key}
                      onClick={(event) => {
                        event.stopPropagation();
                        toggle(key);
                      }}
                    >
                      {link.kind}
                    </button>
                    {!link.working && <span className="activity-quiet"> (stopped)</span>}
                  </td>
                  <td>{link.email ?? ""}</td>
                  <td>
                    <When at={link.made_at} />
                  </td>
                  <td>{link.opens}</td>
                  <td>{link.last_opened_at && <When at={link.last_opened_at} />}</td>
                  <td>{link.accounts_made}</td>
                </tr>
                {open === key && (
                  <tr className="activity-unfolded">
                    <td colSpan={6}>
                      {link.opened.length === 0 ? (
                        "Never opened."
                      ) : (
                        <ul>
                          {link.opened.map((one, at) => (
                            <li key={at}>
                              <When at={one.at} /> · {one.device} · {one.browser}
                            </li>
                          ))}
                        </ul>
                      )}
                    </td>
                  </tr>
                )}
              </tbody>
            );
          })}
        </table>
      </div>
      <h3>Shared videos</h3>
      <div className="activity-table-scroll">
        <table className="activity-table" aria-label="Shared videos">
          <thead>
            <tr>
              <th>Chat</th>
              <th>Owner</th>
              <th>Video</th>
              <th>Made</th>
              <th>Opens</th>
              <th>People</th>
              <th>Plays</th>
              <th>Watched to</th>
              <th>Downloads</th>
              <th>Saw question</th>
              <th>Answer</th>
              <th>Last opened</th>
            </tr>
          </thead>
          {links.shared_videos.map((video, index) => {
            const key = `video ${index}`;
            return (
              <tbody key={key}>
                <tr className="activity-table-row" onClick={() => toggle(key)}>
                  <td>
                    <button
                      type="button"
                      className="activity-unfold tap-area"
                      aria-expanded={open === key}
                      onClick={(event) => {
                        event.stopPropagation();
                        toggle(key);
                      }}
                    >
                      {sessionTitle(video.session, { staff: true })}
                    </button>
                  </td>
                  <td>{video.owner_email}</td>
                  <td>
                    <a className="tap-area" href={video.link} target="_blank" rel="noreferrer">
                      {video.video}
                    </a>
                    {video.stopped_at && <span className="activity-quiet"> (stopped)</span>}
                  </td>
                  <td>
                    <When at={video.made_at} />
                  </td>
                  <td>{video.opens}</td>
                  <td>{video.people}</td>
                  <td>{video.plays}</td>
                  <td>
                    {video.furthest !== null &&
                      `${clock(video.furthest)}${video.length !== null ? ` of ${clock(video.length)}` : ""}`}
                  </td>
                  <td>{video.downloads}</td>
                  <td>{sawQuestion(video)}</td>
                  <td className="activity-answer">
                    {video.answers[0]?.answer}
                    {video.answers.length > 1 && (
                      <span className="activity-quiet"> +{video.answers.length - 1}</span>
                    )}
                  </td>
                  <td>{video.last_opened_at && <When at={video.last_opened_at} />}</td>
                </tr>
                {open === key && (
                  <tr className="activity-unfolded">
                    <td colSpan={12}>
                      <p className="activity-quiet">Made by {video.made_by_email}</p>
                      {video.people_steps.map((one) => (
                        <div key={one.person}>
                          {one.person}
                          <Steps steps={one.steps} of={one.person} />
                        </div>
                      ))}
                      {video.answers.length > 0 && (
                        <ul aria-label="Answers">
                          {video.answers.map((one) => (
                            <li key={one.id}>
                              <When at={one.at} /> · {one.person ?? "Someone"} · answered “
                              {one.answer}”{one.text && `: ${one.text}`}
                            </li>
                          ))}
                        </ul>
                      )}
                      {video.seen.length === 0 ? (
                        video.not_recorded_before ? (
                          `Not recorded before ${video.not_recorded_before}.`
                        ) : (
                          "Never opened."
                        )
                      ) : (
                        <>
                          <ul>
                            {video.seen.map((one) => (
                              <li key={one.id} className={one.mine ? "activity-mine" : undefined}>
                                <When at={one.at} /> ·{" "}
                                {one.mine ? "you" : (one.person ?? "Someone")} · {one.what}
                                {one.device && ` · ${one.device}`}
                                {one.browser && ` · ${one.browser}`}{" "}
                                <button
                                  type="button"
                                  className="text-button activity-mine-button tap-area"
                                  onClick={() => void mark(one)}
                                >
                                  {one.mine ? "Undo" : "This was me"}
                                </button>
                              </li>
                            ))}
                          </ul>
                          {video.not_recorded_before && (
                            <p className="activity-quiet">
                              Not recorded before {video.not_recorded_before}.
                            </p>
                          )}
                        </>
                      )}
                    </td>
                  </tr>
                )}
              </tbody>
            );
          })}
        </table>
      </div>
    </div>
  );
}
