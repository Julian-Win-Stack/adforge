import { useEffect, useState } from "react";
import type { ActivityLink } from "./Activity";
import { ApiError } from "./api";
import { listShops, type ShopGroup, type ShopList, type ShopRow } from "./activityApi";
import { ACTIVITY_REFRESH_MS, seenAgo, StepsTrack, When } from "./activityParts";
import { PersonTimeline } from "./PersonTimeline";
import { ReplyPile } from "./ReplyPile";
import { ShopPanel } from "./ShopPanel";
import { OpenThread } from "./ShopThread";
import { WatchBar } from "./WatchBar";

/** What a pressed number is called beside the search. */
const NAMES: Record<ShopGroup, string> = {
  sent: "Sent a video",
  opened: "Opened",
  watched: "Watched",
  part: "Stopped partway",
  end: "Watched to the end",
  downloaded: "Downloaded",
  saw_question: "Saw the question",
  answered: "Answered",
  watched_no_app: "Watched, not in the app",
  watched_in_app: "Watched, in the app",
  in_app: "In the app",
};
const STEPS: ShopGroup[] = ["sent", "opened", "watched", "downloaded", "saw_question", "answered"];
const APART: ShopGroup[] = ["watched_no_app", "watched_in_app"];
const INSIDE_WATCHED: [ShopGroup, string][] = [
  ["part", "stopped partway"],
  ["end", "to the end"],
];

/** Staff's Shops: how many shops got how far with the videos they were sent, each number a
 * press away from exactly who, and one row per shop that opens everything about it. */
export function ShopsTab({
  start,
  onOpenChat,
  onToSend,
}: {
  /** The shop, and the account's timeline, to open on. */
  start: ActivityLink;
  onOpenChat: (sessionId: string, at: ActivityLink) => void;
  onToSend: () => void;
}) {
  const [list, setList] = useState<ShopList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<ShopGroup | null>(null);
  const [search, setSearch] = useState("");
  const [picked, setPicked] = useState<string | null>(
    start.shop ?? (start.person === null ? null : `account:${start.person}`),
  );
  // The account whose timeline stands in the shop's place, and the moment it opens on.
  const [timeline, setTimeline] = useState<{ account: number; at?: string } | null>(
    start.person === null ? null : { account: start.person },
  );
  // Counts up to ask again at once, as after a reply was moved to another pile.
  const [asked, setAsked] = useState(0);

  useEffect(() => {
    let stale = false;
    const load = () =>
      listShops()
        .then((found) => {
          if (stale) return;
          setList(found);
          setError(null);
        })
        .catch((e: unknown) => {
          if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load the shops.");
        });
    void load();
    const timer = window.setInterval(() => void load(), ACTIVITY_REFRESH_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [asked]);

  const isPicked = (row: ShopRow) => row.key === picked || `account:${row.account}` === picked;
  const openChat = (sessionId: string) =>
    onOpenChat(sessionId, { person: timeline?.account ?? null, tab: "shops", shop: picked });
  const askAgain = () => setAsked((times) => times + 1);
  const pickedName = list?.shops.find(isPicked)?.name ?? "the shop";

  return (
    <>
      {error && (
        <p role="alert" className="activity-error">
          {error}
        </p>
      )}
      <div
        className="activity-body"
        data-picked={picked !== null || undefined}
        data-timeline={timeline !== null || undefined}
      >
        <div className="activity-people">
          {list === null ? (
            !error && (
              <p className="invite-dialog-text" role="status">
                Getting the shops...
              </p>
            )
          ) : (
            <>
              <Numbers counts={list.counts} filter={filter} onFilter={setFilter} />
              <Finder
                counts={list.counts}
                filter={filter}
                onFilter={setFilter}
                search={search}
                onSearch={setSearch}
              />
              <Rows
                shops={list.shops}
                filter={filter}
                search={search}
                isPicked={isPicked}
                onPick={(key) => {
                  setPicked(key);
                  setTimeline(null);
                }}
                onMoved={askAgain}
              />
              <UnderTheList list={list} />
            </>
          )}
        </div>
        {timeline !== null ? (
          <PersonTimeline
            key={timeline.account}
            id={timeline.account}
            at={timeline.at}
            back={`Back to ${pickedName}`}
            onBack={() => setTimeline(null)}
            onOpenChat={openChat}
          />
        ) : (
          picked !== null && (
            <ShopPanel
              key={picked}
              shopKey={picked}
              onBack={() => setPicked(null)}
              onOpenChat={openChat}
              onOpenTimeline={(account, at) => setTimeline({ account, at })}
              onToSend={onToSend}
              onChanged={askAgain}
            />
          )
        )}
      </div>
    </>
  );
}

type Filtering = {
  counts: ShopList["counts"];
  filter: ShopGroup | null;
  onFilter: (group: ShopGroup | null) => void;
};

/** The numbers: a press shows exactly those shops, a second press shows all again. */
function Numbers({ counts, filter, onFilter }: Filtering) {
  const press = (group: ShopGroup) => ({
    "aria-pressed": filter === group,
    onClick: () => onFilter(filter === group ? null : group),
  });
  const tile = (group: ShopGroup) => (
    <div className="shops-tile" data-lit={filter === group || undefined}>
      <button type="button" className="shops-tile-press" {...press(group)}>
        <strong>{counts[group]}</strong> <span>{NAMES[group]}</span>
      </button>
      {group === "watched" && (
        <span className="shops-tile-parts">
          {INSIDE_WATCHED.map(([part, words]) => (
            <button key={part} type="button" className="shops-tile-part tap-area" {...press(part)}>
              <strong>{counts[part]}</strong> {words}
            </button>
          ))}
        </span>
      )}
    </div>
  );
  return (
    <section aria-label="Videos you sent">
      <p className="shops-numbers-head">
        <strong>Videos you sent</strong>{" "}
        <span>
          Shops, not page loads. Your own looks are left out. Press a number to see exactly who.
        </span>
      </p>
      <div className="shops-numbers">
        <ol className="shops-tiles">
          {STEPS.map((group) => (
            <li key={group}>{tile(group)}</li>
          ))}
        </ol>
        <ul className="shops-tiles" data-apart="true">
          {APART.map((group) => (
            <li key={group}>{tile(group)}</li>
          ))}
        </ul>
      </div>
    </section>
  );
}

function Finder({
  counts,
  filter,
  onFilter,
  search,
  onSearch,
}: Filtering & { search: string; onSearch: (words: string) => void }) {
  return (
    <div className="shops-finder">
      <input
        type="search"
        className="shops-search"
        aria-label="Search the shops"
        placeholder="Search a shop, email, site or chat"
        value={search}
        onChange={(event) => onSearch(event.target.value)}
      />
      <div className="activity-filter" role="group" aria-label="Which shops">
        <button
          type="button"
          className="activity-filter-choice tap-area"
          aria-pressed={filter === null}
          onClick={() => onFilter(null)}
        >
          All {counts.all}
        </button>
        <button
          type="button"
          className="activity-filter-choice tap-area"
          aria-pressed={filter === "in_app"}
          onClick={() => onFilter(filter === "in_app" ? null : "in_app")}
        >
          In the app {counts.in_app}
        </button>
        {filter !== null && filter !== "in_app" && (
          <button
            type="button"
            className="activity-filter-choice tap-area"
            aria-pressed="true"
            aria-label={`Show all shops again, not only ${NAMES[filter]}`}
            onClick={() => onFilter(null)}
          >
            {NAMES[filter]} {counts[filter]} ✕
          </button>
        )}
      </div>
    </div>
  );
}

function Rows({
  shops,
  filter,
  search,
  isPicked,
  onPick,
  onMoved,
}: {
  shops: ShopRow[];
  filter: ShopGroup | null;
  search: string;
  isPicked: (row: ShopRow) => boolean;
  onPick: (key: string) => void;
  onMoved: () => void;
}) {
  const words = search.trim().toLowerCase();
  const shown = shops.filter(
    (row) => (filter === null || row.groups.includes(filter)) && row.search.includes(words),
  );
  if (shown.length === 0) {
    return (
      <p className="invite-dialog-text">
        {shops.length === 0 ? "No shop has been sent a video or signed up yet." : "No shop fits."}
      </p>
    );
  }
  return (
    <ul className="shops-list" aria-label="Shops">
      {shown.map((row) => (
        <Row key={row.key} row={row} picked={isPicked(row)} onPick={onPick} onMoved={onMoved} />
      ))}
    </ul>
  );
}

/** One shop: who, what it did with the videos, where it is in the app. The whole row opens it;
 * its reply's pile and its email thread are controls of their own. */
function Row({
  row,
  picked,
  onPick,
  onMoved,
}: {
  row: ShopRow;
  picked: boolean;
  onPick: (key: string) => void;
  onMoved: () => void;
}) {
  const { video, note, app } = row;
  const thread = row.shop?.thread ?? null;
  return (
    <li className="shops-row" data-picked={picked || undefined}>
      <button
        type="button"
        className="shops-row-press"
        aria-label={`Open ${row.name}`}
        aria-current={picked || undefined}
        onClick={() => onPick(row.key)}
      >
        <span className="shops-row-part">
          <strong className="activity-shop-name">{row.name}</strong>
          {row.facts.length > 0 && <span className="shops-quiet">{row.facts.join(" · ")}</span>}
          {row.reason && <span className="shops-warn">{row.reason}</span>}
        </span>
        <span className="shops-row-part">
          <span className="shops-line">
            <strong>{video.words}</strong>
            <WatchBar furthest={video.furthest} length={video.length} />
            {video.more.map((one) => (
              <span key={one}>· {one}</span>
            ))}
          </span>
          {note && <span className={note.warn ? "shops-warn" : "shops-quiet"}>{note.words}</span>}
          {thread?.letter && (
            <span className="shops-quiet">
              Answered {thread.letter.letter} by email: “{thread.letter.says}”
            </span>
          )}
        </span>
        <span className="shops-row-part">
          <span className="shops-line" data-quiet={row.steps.length === 0 || undefined}>
            <span>
              {app.words}
              {app.bold && <strong>{app.bold}</strong>}
            </span>
          </span>
          {row.steps.length > 0 && <StepsTrack steps={row.steps} stoppedAt={row.stopped_at} />}
        </span>
      </button>
      <div className="shops-row-side">
        {thread?.reply && (
          <ReplyPile
            key={thread.reply.id}
            shop={row.name}
            reply={thread.reply}
            neverWrite={thread.never_write}
            bare
            onMoved={onMoved}
          />
        )}
        <OpenThread shop={row.name} url={thread?.url ?? null} />
        <span className="shops-row-when">
          {row.on_now ? (
            <span className="activity-on-now">
              <span className="activity-on-now-dot" aria-hidden="true" />
              on now
            </span>
          ) : (
            row.when && <When at={row.when} words={seenAgo(row.when)} />
          )}
        </span>
      </div>
    </li>
  );
}

function UnderTheList({ list }: { list: ShopList }) {
  return (
    <>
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
      <div className="shops-notes">
        {list.notes.map((words) => (
          <p key={words} className="activity-quiet">
            {words}
          </p>
        ))}
      </div>
    </>
  );
}
