import { useState } from "react";
import type { ActivityRow } from "./activityApi";
import { duration, fullTime, timeOfDay } from "./activityParts";
import { ChatLink } from "./ChatLink";
import { CopyText } from "./CopyText";
import { ChevronIcon, PlayIcon } from "./icons";
import { recordingAddress } from "./RecordingPage";
import { sessionTitle } from "./sessionTitle";
import { isProblem, rowKeys } from "./timelineRows";
import { WatchBar } from "./WatchBar";

// A gap this long or longer gets its own line between rows.
const GAP_LINE_SECONDS = 60;

/** Rows inside a folded one shown at first: the same failed call can be hundreds. */
const FOLDED_AT_FIRST = 50;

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

export function sameDay(a: string, b: string): boolean {
  return new Date(a).toDateString() === new Date(b).toDateString();
}

type Around = {
  /** The account whose timeline it is; null for a shop with none yet. */
  person: number | null;
  onOpenChat: (sessionId: string) => void;
};

/** Rows of a timeline, oldest first, with a heading where a new day starts. */
export function TimelineRows({
  label,
  rows,
  day = null,
  ...around
}: Around & {
  label: string;
  rows: ActivityRow[];
  /** A time on the day already named above the rows. */
  day?: string | null;
}) {
  const keys = rowKeys(rows);
  const names = namesChat(rows);
  return (
    <ol className="activity-row-list" aria-label={label}>
      {rows.map((one, index) => {
        const lastDay = rows[index - 1]?.at ?? day;
        return (
          <TimelineRow
            key={keys[index]}
            row={one}
            newDay={lastDay === null || !sameDay(lastDay, one.at)}
            nameChat={names[index]}
            {...around}
          />
        );
      })}
    </ol>
  );
}

/** Which rows name their chat: only where it is another than the one named last. An older
 * server's rows, with no id, all do, as they always did. */
function namesChat(rows: ActivityRow[]): boolean[] {
  let last: string | null = null;
  return rows.map(({ id, session }) => {
    if (session === null) return false;
    const names = id === undefined || session.id !== last;
    last = session.id;
    return names;
  });
}

function TimelineRow({
  person,
  row,
  newDay,
  nameChat,
  onOpenChat,
}: Around & {
  row: ActivityRow;
  newDay: boolean;
  nameChat: boolean;
}) {
  const { gap } = row;
  const longGap = gap !== null && gap.seconds >= GAP_LINE_SECONDS;
  return (
    <>
      {longGap && <li className="activity-gap">{gapLine(gap)}</li>}
      {newDay && (
        <li className="activity-day">
          <h4>{dayHeading(row.at)}</h4>
        </li>
      )}
      <li className="activity-row" data-by={row.by} data-warn={isProblem(row) || undefined}>
        <RowLine
          person={person}
          row={row}
          nameChat={nameChat}
          gap={longGap ? null : gap}
          onOpenChat={onOpenChat}
        />
      </li>
    </>
  );
}

/** One row: its line, the rows folded inside it, and what is stored about it. */
function RowLine({
  person,
  row,
  nameChat,
  gap,
  onOpenChat,
}: Around & { row: ActivityRow; nameChat: boolean; gap: ActivityRow["gap"] }) {
  const [open, setOpen] = useState(false);
  const [unfolded, setUnfolded] = useState(false);
  const { session, recording, folded } = row;
  const watch =
    recording && person !== null ? recordingAddress({ person, ...recording }) : undefined;
  // An older server names the recording and the replay only in a visit's details.
  const oldRecording = watch === undefined ? row.details.recording : undefined;
  const replay = row.kind === "visit_started" ? row.details.replay : undefined;
  const text = row.text && !row.label.includes(`“${row.text}”`) ? row.text : null;
  const links =
    (session && nameChat) || typeof oldRecording === "string" || typeof replay === "string";

  return (
    <>
      <div
        className="activity-row-line"
        onClick={(event) => {
          // A press on a link or a button in the row is its own, and so is picking out words.
          if ((event.target as Element).closest("a, button")) return;
          if (window.getSelection()?.toString()) return;
          setOpen(!open);
        }}
      >
        <button
          type="button"
          className="activity-row-open tap-area"
          aria-expanded={open}
          aria-label={`Details of “${row.label}”`}
          onClick={() => setOpen(!open)}
        >
          <ChevronIcon size={12} />
        </button>
        <time className="activity-row-time" dateTime={row.at} title={fullTime(row.at)}>
          {timeOfDay(row.at)}
        </time>
        <div className="activity-row-words">
          <span>
            <span className="activity-row-label">{row.label}</span>
            <PlayedBar row={row} />
            {folded && (
              <button
                type="button"
                className="activity-row-count tap-area"
                aria-expanded={unfolded}
                aria-label={`Show the ${folded.length} rows inside “${row.label}”`}
                onClick={() => setUnfolded(!unfolded)}
              >
                {folded.length} rows <ChevronIcon size={10} />
              </button>
            )}
            {row.by_staff && <span className="activity-by-staff">probably you</span>}
          </span>
          {text && <span className="activity-row-text">{text}</span>}
          {links && (
            <span className="activity-row-links">
              {session && nameChat && (
                <ChatLink id={session.id} onOpen={onOpenChat}>
                  {sessionTitle(session, { staff: true })}
                  {session.hidden && " (deleted)"}
                </ChatLink>
              )}
              {typeof oldRecording === "string" && person !== null && (
                <NewTab href={recordingAddress({ person, page: oldRecording, at: row.at })}>
                  Watch recording
                </NewTab>
              )}
              {typeof replay === "string" && <NewTab href={replay}>Watch replay</NewTab>}
            </span>
          )}
        </div>
        <span className="activity-row-side">
          {gap !== null && gap.seconds >= 1 && (
            <span className="activity-row-gap">+{duration(gap.seconds)}</span>
          )}
          {watch && (
            <a
              className="activity-row-watch tap-area"
              href={watch}
              target="_blank"
              rel="noreferrer"
              aria-label="Watch from here"
              title="Watch from here"
            >
              <PlayIcon size={12} />
            </a>
          )}
        </span>
      </div>
      {unfolded && folded && <Folded person={person} rows={folded} onOpenChat={onOpenChat} />}
      {open && <Stored row={row} watch={watch} onOpenChat={onOpenChat} />}
    </>
  );
}

function NewTab({ href, children }: { href: string; children: string }) {
  return (
    <a className="tap-area" href={href} target="_blank" rel="noreferrer">
      {children}
    </a>
  );
}

/** How far a play got, beside its words; nothing for one that never started. */
function PlayedBar({ row }: { row: ActivityRow }) {
  const { furthest, length, started } = row.details;
  if (!["play", "shared_play"].includes(row.kind) || started === false) return null;
  if (typeof furthest !== "number" || typeof length !== "number") return null;
  return <WatchBar furthest={furthest} length={length} />;
}

function Folded({ person, rows, onOpenChat }: Around & { rows: ActivityRow[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, FOLDED_AT_FIRST);
  const keys = rowKeys(rows);
  return (
    <ol className="activity-folded" aria-label="Rows inside">
      {shown.map((one, index) => (
        <li key={keys[index]} data-warn={isProblem(one) || undefined}>
          <RowLine
            person={person}
            row={one}
            nameChat={false}
            gap={one.gap}
            onOpenChat={onOpenChat}
          />
        </li>
      ))}
      {rows.length > shown.length && (
        <li>
          <button type="button" className="text-button tap-area" onClick={() => setAll(true)}>
            Show {rows.length - shown.length} more
          </button>
        </li>
      )}
    </ol>
  );
}

/** Everything stored about a row, by its stored names. */
function Stored({
  row,
  watch,
  onOpenChat,
}: {
  row: ActivityRow;
  watch: string | undefined;
  onOpenChat: (sessionId: string) => void;
}) {
  const facts: [string, unknown][] = [
    ["kind", row.kind],
    ["by", row.by],
    ["group", row.group],
    ["id", row.id],
    ["page load", row.page],
    ["chat", row.session?.id],
    ["count", row.count],
    ["over_seconds", row.over_seconds],
    ["time (UTC)", new Date(row.at).toISOString()],
  ];
  return (
    <div className="activity-stored">
      <Values label="Stored details" values={Object.entries(row.details)} />
      <Values
        label="The row"
        values={facts.filter(([, value]) => value !== undefined && value !== null)}
      />
      <p className="activity-row-links">
        <CopyText words="Copy JSON" text={() => Promise.resolve(JSON.stringify(row, null, 2))} />
        {watch && <NewTab href={watch}>Watch from here</NewTab>}
        {row.session && (
          <ChatLink id={row.session.id} onOpen={onOpenChat}>
            Open the chat
          </ChatLink>
        )}
      </p>
    </div>
  );
}

function Values({ label, values }: { label: string; values: [string, unknown][] }) {
  if (values.length === 0) return null;
  return (
    <dl className="activity-values" aria-label={label}>
      {values.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd data-blank={value === null || value === "" || undefined}>{written(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

function written(value: unknown): string {
  if (value === "") return "blank";
  return typeof value === "string" ? value : JSON.stringify(value);
}
