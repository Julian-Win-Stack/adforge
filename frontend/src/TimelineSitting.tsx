import type { ActivityRow, Sitting } from "./activityApi";
import { dayAndMinute, dayHeading, duration, fullTime, sameDay } from "./activityParts";
import { ChevronIcon } from "./icons";
import { recordingAddress } from "./RecordingPage";
import { TimelineRows } from "./TimelineRow";

/** One stretch of using the app: a line that says what it was, with its rows under it. */
export function TimelineSitting({
  person,
  sitting,
  before,
  rows,
  open,
  loading,
  problems,
  onToggle,
  onOpenChat,
}: {
  person: number;
  sitting: Sitting;
  /** The sitting before it, for how long they were away. */
  before: Sitting | undefined;
  /** Its rows that fit the filters. */
  rows: ActivityRow[];
  open: boolean;
  /** Older rows of it are still on their way. */
  loading: boolean;
  problems: number;
  onToggle: () => void;
  onOpenChat: (sessionId: string) => void;
}) {
  const away = before ? (Date.parse(sitting.start) - Date.parse(before.end)) / 1000 : null;
  const facts = [
    duration(sitting.length_seconds),
    sitting.on_page_seconds !== null && `${duration(sitting.on_page_seconds)} on the page`,
    sitting.active_seconds !== null && `${duration(sitting.active_seconds)} doing something`,
    ...sitting.devices,
  ].filter(Boolean);
  return (
    <>
      {away !== null && away > 0 && <p className="activity-between">{duration(away)} away</p>}
      <section
        className="activity-sitting"
        aria-label={`Sitting ${sitting.number}`}
        data-open={open || undefined}
      >
        <h4 className="activity-sitting-when" data-keep={`sitting ${sitting.number}`}>
          <button type="button" className="tap-area" aria-expanded={open} onClick={onToggle}>
            <ChevronIcon size={14} />
            <span title={`${fullTime(sitting.start)} to ${fullTime(sitting.end)}`}>
              {dayHeading(sitting.start)}, {hours(sitting)}
            </span>
            <span className="activity-sitting-number">#{sitting.number}</span>
          </button>
          {sitting.live && (
            <span className="activity-on-now">
              <span className="activity-on-now-dot" aria-hidden="true" />
              on now
            </span>
          )}
          {sitting.by_staff && <span className="activity-by-staff">probably you</span>}
        </h4>
        <div className="activity-sitting-about">
          <p className="activity-sitting-facts">
            {facts.join(" · ")}
            {problems > 0 && (
              <span className="activity-sitting-problems">
                {" · "}
                {problems} {problems === 1 ? "problem" : "problems"}
              </span>
            )}
          </p>
          {sitting.sentence && <p className="activity-sitting-said">{sitting.sentence}</p>}
          {sitting.recordings.length > 0 && (
            <p className="activity-row-links">
              {sitting.recordings.map((one, index) => (
                <a
                  key={one.page}
                  className="tap-area"
                  href={recordingAddress({ person, ...one })}
                  target="_blank"
                  rel="noreferrer"
                >
                  {sitting.recordings.length === 1
                    ? "Watch recording"
                    : `Watch recording ${index + 1}`}
                </a>
              ))}
            </p>
          )}
        </div>
        {open && (
          <div className="activity-sitting-rows">
            {loading && (
              <p className="activity-quiet" role="status">
                Getting its earlier rows...
              </p>
            )}
            {rows.length > 0 ? (
              <TimelineRows
                label={`Rows of sitting ${sitting.number}`}
                rows={rows}
                day={sitting.start}
                person={person}
                onOpenChat={onOpenChat}
              />
            ) : (
              !loading && <p className="activity-quiet">No row in it fits what is shown.</p>
            )}
          </div>
        )}
      </section>
    </>
  );
}

/** "9:31 PM to 10:12 PM", with the day of the end where it is another. */
function hours({ start, end }: Sitting): string {
  const from = dayAndMinute(start, start);
  if (!sameDay(start, end)) return `${from} to ${dayAndMinute(end)}`;
  const to = dayAndMinute(end, end);
  return from === to ? from : `${from} to ${to}`;
}
