import { useState, type ReactNode } from "react";
import type { ShopStory, StoryBlock, StoryRow, StoryVideo } from "./activityApi";
import {
  dayHeading,
  duration,
  exactTime,
  fullTime,
  sameDay,
  shortDay,
  timeOfDay,
  When,
} from "./activityParts";
import { ChatLink } from "./ChatLink";
import { ChevronIcon } from "./icons";
import { sessionTitle } from "./sessionTitle";

/** What a shop did, first thing on its panel: a line per video it was sent, then a block per time
 * it came to the app, with everything told in words and to the second. */
export function ShopStoryView({
  story,
  noPerson,
  onOpenChat,
  onOpenTimeline,
}: {
  story: ShopStory;
  /** Why the shop has no account, in words. */
  noPerson: string | null;
  onOpenChat: (sessionId: string) => void;
  /** Opens every row of the account's timeline, at this moment. */
  onOpenTimeline: (at: string) => void;
}) {
  const { videos, blocks } = story;
  // Blocks turned from how they start: today's open, older ones closed.
  const [turned, setTurned] = useState<ReadonlySet<string>>(new Set());
  const now = new Date().toISOString();
  const days = new Set(blocks.map((one) => dayHeading(one.start))).size;

  function turn(block: string) {
    setTurned((before) => {
      const next = new Set(before);
      if (!next.delete(block)) next.add(block);
      return next;
    });
  }

  return (
    <section className="shop-story" aria-label="What they did">
      <h4>Videos you sent</h4>
      {videos.length === 0 ? (
        <p className="activity-quiet">No video sent.</p>
      ) : (
        <ul className="story-videos" aria-label="Videos you sent, in short">
          {videos.map((video) => (
            <VideoLine key={video.id} video={video} />
          ))}
        </ul>
      )}
      <h4>
        Each time they came to the app
        {blocks.length > 0 &&
          ` · ${blocks.length === 1 ? "once" : `${blocks.length} times`} on ${days} ${days === 1 ? "day" : "days"}`}
      </h4>
      {blocks.length === 0 && (
        <p className="activity-quiet">{noPerson ?? "Nothing recorded in the app yet."}</p>
      )}
      {runs(blocks).map((run) => {
        const told = run.map((block) => (
          <Block
            key={block.start}
            block={block}
            today={sameDay(block.start, now)}
            open={
              (sameDay(block.start, now) || sameDay(block.end, now)) !== turned.has(block.start)
            }
            onTurn={() => turn(block.start)}
            onOpenChat={onOpenChat}
            onOpenTimeline={() => onOpenTimeline(block.start)}
          />
        ));
        // Named by its first look, which stays while newer ones come in.
        const first = run[run.length - 1].start;
        return run.length === 1 ? (
          told
        ) : (
          <QuickLooks key={`looks ${first}`} many={run.length} first={first} last={run[0].start}>
            {told}
          </QuickLooks>
        );
      })}
    </section>
  );
}

const isQuickLook = (block: StoryBlock) => !block.real && !block.by_staff && !block.live;

/** The blocks, with quick looks that follow each other together. */
function runs(blocks: StoryBlock[]): StoryBlock[][] {
  const found: StoryBlock[][] = [];
  for (const block of blocks) {
    const last = found[found.length - 1];
    if (last && isQuickLook(last[0]) && isQuickLook(block)) last.push(block);
    else found.push([block]);
  }
  return found;
}

/** A run of quick looks as one line, which a press opens. */
function QuickLooks({
  many,
  first,
  last,
  children,
}: {
  many: number;
  first: string;
  last: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const days = sameDay(first, last) ? shortDay(first) : `${shortDay(first)} to ${shortDay(last)}`;
  return (
    <>
      <button
        type="button"
        className="story-looks tap-area"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <ChevronIcon size={14} />
        <span>
          {many} quick looks · {days}
        </span>
      </button>
      {open && children}
    </>
  );
}

function VideoLine({ video }: { video: StoryVideo }) {
  return (
    <li className="story-video">
      <span className="story-video-sent">
        {video.name} · {video.emailed ? "sent" : "link made"}{" "}
        <When at={video.sent_at} words={exactTime(video.sent_at)} />
      </span>
      <div className="story-video-people">
        {video.not_opened !== null && <p className="story-warn">{video.not_opened}</p>}
        {video.people.map((one, index) => {
          const opened = (
            <>
              <When at={one.opened_at} words={exactTime(one.opened_at)} />
              {one.device && ` on a ${one.device}`}
              {one.not_told_apart && " (maybe more than one person)"}
            </>
          );
          const watched = (
            <span
              className="story-watched"
              data-end={one.to_the_end || undefined}
              data-warn={one.warn || undefined}
            >
              {index === 0 ? one.watched[0].toUpperCase() + one.watched.slice(1) : one.watched}
            </span>
          );
          const did = one.did.map((words) => ` · ${words}`).join("");
          return index === 0 ? (
            <p key={one.opened_at}>
              {watched} · opened {opened}
              {did}
            </p>
          ) : (
            <p key={one.opened_at} className="story-again">
              Opened again {opened} · {watched}
              {did}
            </p>
          );
        })}
      </div>
    </li>
  );
}

function Block({
  block,
  today,
  open,
  onTurn,
  onOpenChat,
  onOpenTimeline,
}: {
  block: StoryBlock;
  today: boolean;
  open: boolean;
  onTurn: () => void;
  onOpenChat: (sessionId: string) => void;
  onOpenTimeline: () => void;
}) {
  const { start, end } = block;
  const day = `${today ? "Today, " : ""}${dayHeading(start)}`;
  const until = sameDay(start, end) ? timeOfDay(end) : exactTime(end);
  const when = `${day} · ${timeOfDay(start)} to ${until}`;
  return (
    <section className="story-block" aria-label={when}>
      <div className="story-block-head">
        <button
          type="button"
          className="story-block-when tap-area"
          aria-expanded={open}
          title={`${fullTime(start)} to ${fullTime(end)}`}
          onClick={onTurn}
        >
          <ChevronIcon size={14} />
          <span>{when}</span>
        </button>
        <span className="story-block-facts">
          {[duration(block.length_seconds), ...block.devices].join(" · ")}
        </span>
        {block.live && (
          <span className="activity-on-now">
            <span className="activity-on-now-dot" aria-hidden="true" />
            on now
          </span>
        )}
        {block.away_seconds !== null && (
          <span className="story-block-back">came back after {duration(block.away_seconds)}</span>
        )}
        {block.by_staff && <span className="activity-by-staff">(probably you)</span>}
        {!open && block.sentence && <span className="story-block-facts">{block.sentence}</span>}
      </div>
      {block.also.map((one) => (
        <p key={one.email} className="story-warn">
          This browser is also {one.email}:{" "}
          {one.did.map((did, index) => (
            <span key={index}>
              {index > 0 && "; "}
              {did.what}, <When at={did.at} words={exactTime(did.at)} />
            </span>
          ))}
        </p>
      ))}
      {open && (
        <>
          <ol className="story-rows">
            {block.rows.map((row) => (
              <Row key={row.id} row={row} day={start} onOpenChat={onOpenChat} />
            ))}
          </ol>
          <button
            type="button"
            className="story-every tap-area"
            aria-label={`Show every tap and scroll of ${when}`}
            onClick={onOpenTimeline}
          >
            Show every tap and scroll
          </button>
        </>
      )}
    </section>
  );
}

function Row({
  row,
  day,
  onOpenChat,
}: {
  row: StoryRow;
  /** The block's start: a row of another day says its day. */
  day: string;
  onOpenChat: (sessionId: string) => void;
}) {
  const [all, setAll] = useState(false);
  const { chat } = row;
  return (
    <li className="story-row" data-who={row.who} data-warn={row.warn || undefined}>
      <When at={row.at} words={sameDay(row.at, day) ? timeOfDay(row.at) : exactTime(row.at)} />
      <span className="story-row-words">
        {row.what}
        {row.said && (
          <>
            :{" "}
            <span className="story-said">“{all && row.whole !== null ? row.whole : row.said}”</span>
          </>
        )}
        {row.after && ` ${row.after}`}
        {chat && (
          <>
            {" "}
            {chat.hidden ? (
              `“${sessionTitle(chat, { staff: true })}”`
            ) : (
              <ChatLink id={chat.id} onOpen={onOpenChat}>
                “{sessionTitle(chat, { staff: true })}”
              </ChatLink>
            )}
          </>
        )}
        {row.whole !== null && (
          <button
            type="button"
            className="story-whole tap-area"
            aria-expanded={all}
            onClick={() => setAll(!all)}
          >
            {all ? "Show less" : "Show all"}
          </button>
        )}
      </span>
    </li>
  );
}
