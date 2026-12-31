import { useEffect, useRef, useState } from "react";
import type { ActivityLink } from "./Activity";
import { ApiError } from "./api";
import {
  sentDays,
  type AppLine,
  type DayCount,
  type OpenedRow,
  type SentDay,
  type SentDays,
  type SentRow,
} from "./activityApi";
import { ACTIVITY_REFRESH_MS } from "./activityParts";
import { ListWithShop, useOpenShop } from "./OpenShop";
import { OpenThread } from "./ShopThread";
import { WatchBar } from "./WatchBar";

const COUNTS: [DayCount, string][] = [
  ["sent", "Sent"],
  ["opened", "Opened"],
  ["watched", "Watched"],
  ["end", "To the end"],
  ["pressed_download", "Pressed Download"],
  ["answered", "Answered"],
  ["started_after", "Started in the app after"],
];
const NOT_OPENED_SHOWN = 6;

/** Staff's By day: for every day videos were sent, which shops got one and what each did with
 * that day's videos. */
export function SentDaysTab({
  start,
  onOpenChat,
  onToSend,
}: {
  /** The shop to open on, and the day it is on. */
  start: ActivityLink;
  onOpenChat: (sessionId: string, at: ActivityLink) => void;
  onToSend: () => void;
}) {
  const [found, setFound] = useState<SentDays | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [opened, setOpened] = useState<Record<string, boolean>>(
    start.day ? { [start.day]: true } : {},
  );
  // The day the open shop was picked on.
  const [day, setDay] = useState(start.day);
  const open = useOpenShop(start);
  const pickedButton = useRef<HTMLButtonElement>(null);
  const [asked, setAsked] = useState(0);

  useEffect(() => {
    let stale = false;
    const load = () =>
      sentDays()
        .then((days) => {
          if (stale) return;
          setFound(days);
          setError(null);
          // The newest day is open. It stays so when a newer one comes in while it is read.
          const newest = days.days[0]?.day;
          if (newest) setOpened((now) => ({ [newest]: true, ...now }));
        })
        .catch((e: unknown) => {
          if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load the days.");
        });
    void load();
    const timer = window.setInterval(() => void load(), ACTIVITY_REFRESH_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [asked]);

  const its = found?.days.find((one) => one.day === day);
  const picked = its?.opened.find((one) => one.key === open.picked);

  function goBack() {
    // On a narrow screen the list was away: back to the row that was pressed.
    const button = pickedButton.current;
    open.pick(null);
    requestAnimationFrame(() => button?.focus());
  }

  return (
    <>
      {error && (
        <p role="alert" className="activity-error">
          {error}
        </p>
      )}
      <ListWithShop
        open={open}
        name={picked?.name ?? "the shop"}
        back={its ? `Back to ${its.name}` : "Back to the days"}
        at={{ tab: "days", day }}
        onBack={goBack}
        onOpenChat={onOpenChat}
        onToSend={onToSend}
        onChanged={() => setAsked((times) => times + 1)}
      >
        <p className="days-lead">
          <strong>Videos you sent, by the day they went out.</strong> Pacific time. Shops, not page
          loads. Your own looks are left out. Each number is only about that day's video.
        </p>
        {found === null ? (
          !error && (
            <p className="invite-dialog-text" role="status">
              Getting the days...
            </p>
          )
        ) : (
          <>
            {found.days.length === 0 && (
              <p className="invite-dialog-text">No shop has been sent a video yet.</p>
            )}
            {found.days.map((one) => (
              <Day
                key={one.day}
                day={one}
                open={opened[one.day] ?? false}
                onToggle={() => setOpened((now) => ({ ...now, [one.day]: !now[one.day] }))}
                picked={one.day === day ? open.picked : null}
                pickedButton={pickedButton}
                onPick={(key) => {
                  setDay(one.day);
                  open.pick(key);
                }}
              />
            ))}
            <NoEmail found={found.no_email} />
          </>
        )}
      </ListWithShop>
    </>
  );
}

type Picking = {
  /** The key of the shop that is open from this day. */
  picked: string | null;
  pickedButton: React.RefObject<HTMLButtonElement | null>;
  onPick: (key: string) => void;
};

function Day({
  day,
  open,
  onToggle,
  ...picking
}: { day: SentDay; open: boolean; onToggle: () => void } & Picking) {
  const [all, setAll] = useState(false);
  const shown = all ? day.not_opened : day.not_opened.slice(0, NOT_OPENED_SHOWN);
  const more = day.not_opened.length - shown.length;
  return (
    <section className="days-day" aria-label={day.name}>
      <h3>
        <button type="button" className="days-head" aria-expanded={open} onClick={onToggle}>
          <span className="days-caret" aria-hidden="true">
            {open ? "▾" : "▸"}
          </span>
          <span>{day.name}</span>{" "}
          <span className="days-many">
            {day.counts.sent} {day.counts.sent === 1 ? "shop" : "shops"}
          </span>
        </button>
      </h3>
      <Counts counts={day.counts} open={open} />
      {day.note && <p className="days-note">{day.note}</p>}
      {open && day.opened.length > 0 && (
        <>
          <h4>Opened it · {day.opened.length}</h4>
          <ul aria-label={`Opened it, ${day.name}`}>
            {day.opened.map((row) => (
              <Opened key={row.key} row={row} {...picking} />
            ))}
          </ul>
        </>
      )}
      {open && day.not_opened.length > 0 && (
        <>
          <h4>Not opened yet · {day.not_opened.length}</h4>
          <ul aria-label={`Not opened yet, ${day.name}`}>
            {shown.map((row) => (
              <li key={row.key} className="days-row" data-quiet="true">
                <Top row={row} sent={row.sent} />
                {row.app && <InTheApp app={row.app} />}
              </li>
            ))}
          </ul>
          {more > 0 && (
            <button type="button" className="days-more tap-area" onClick={() => setAll(true)}>
              Show {more} more
            </button>
          )}
        </>
      )}
    </section>
  );
}

/** The day in numbers. On a narrow screen a closed day says them in one sentence. */
function Counts({ counts, open }: { counts: SentDay["counts"]; open: boolean }) {
  const part = (name: DayCount, words: string) => (
    <span data-zero={counts[name] === 0 || undefined}>
      <strong>{counts[name]}</strong> {words}
    </span>
  );
  return (
    <>
      <ul className="days-counts" data-open={open || undefined}>
        {COUNTS.map(([name, words]) => (
          <li key={name} data-zero={counts[name] === 0 || undefined}>
            <strong>{counts[name]}</strong> {words}
          </li>
        ))}
      </ul>
      {!open && (
        <p className="days-sentence">
          {part("sent", "sent")} · {part("opened", "opened")} · {part("watched", "watched")} (
          {part("end", "to the end")}) · {part("pressed_download", "pressed Download")} ·{" "}
          {part("answered", "answered")} · {part("started_after", "started in the app after")}
        </p>
      )}
    </>
  );
}

const ENDINGS: Record<string, string> = { one: "st", two: "nd", few: "rd", other: "th" };

/** 2nd, 3rd, 11th. */
function ordinal(number: number): string {
  return `${number}${ENDINGS[new Intl.PluralRules("en", { type: "ordinal" }).select(number)]}`;
}

/** Who it is, and when and from where the video was sent. */
function Top({ row, sent }: { row: SentRow; sent: string }) {
  return (
    <>
      <div className="days-top">
        <strong className="activity-shop-name">{row.name}</strong>
        {row.nth > 1 && (
          <span className="days-chip" data-tone="blue">
            {ordinal(row.nth)} video
          </span>
        )}
        {row.typed_by_hand && (
          <span className="days-chip" data-tone="amber">
            typed by hand
          </span>
        )}
        <span className="days-sent">{sent}</span>
      </div>
      {row.reason && <p className="shops-warn">{row.reason}</p>}
    </>
  );
}

function InTheApp({ app }: { app: AppLine }) {
  return (
    <p className="shops-quiet">
      {app.words}
      {app.bold && <strong>{app.bold}</strong>}
      {app.after && ` (${app.after})`}
    </p>
  );
}

function Opened({ row, picked, pickedButton, onPick }: { row: OpenedRow } & Picking) {
  const { did, first_open: first } = row;
  const isPicked = picked === row.key;
  return (
    <li className="days-row" data-picked={isPicked || undefined}>
      <Top row={row} sent={`sent ${row.sent}`} />
      <p className="days-did">
        <strong data-warn={did.warn || undefined}>{did.words}</strong>{" "}
        <WatchBar furthest={did.furthest} length={did.length} />
        {did.more.map((one) => ` · ${one}`)}
      </p>
      <p className="shops-quiet">
        Opened {first.at} · <strong>{first.after}</strong>
        {first.more.map((one) => ` · ${one}`)}
      </p>
      <InTheApp app={row.app} />
      <div className="days-links">
        <button
          type="button"
          ref={isPicked ? pickedButton : undefined}
          className="activity-thread tap-area"
          aria-label={`Everything it did, ${row.name}`}
          aria-current={isPicked || undefined}
          onClick={() => onPick(row.key)}
        >
          Everything it did
        </button>
        <OpenThread shop={row.name} url={row.thread} />
        {row.links.map((link) => (
          <a
            key={link.page}
            className="activity-thread tap-area"
            href={link.page}
            target="_blank"
            rel="noreferrer"
          >
            Watch link{row.links.length > 1 && `, ${link.name}`} ↗
          </a>
        ))}
      </div>
    </li>
  );
}

function NoEmail({ found }: { found: SentDays["no_email"] }) {
  const [shown, setShown] = useState(false);
  if (found.videos === 0) return null;
  return (
    <div className="days-no-email">
      <p>
        {found.videos === 1
          ? "1 video has a watch link but no email was found, so it is on no day."
          : `${found.videos} videos have a watch link but no email was found, so they are on no day.`}{" "}
        <button
          type="button"
          className="activity-thread tap-area"
          aria-expanded={shown}
          onClick={() => setShown(!shown)}
        >
          {shown ? "Hide them" : "Show them"}
        </button>
      </p>
      {shown && (
        <ul aria-label="Videos with no email found">
          {found.shops.map((one, index) => (
            <li key={index}>
              <strong>{one.name}</strong> · link made {one.made}
              {one.videos > 1 && ` · ${one.videos} videos`} ·{" "}
              {one.opened === 0 ? "not opened" : one.videos > 1 ? `${one.opened} opened` : "opened"}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
