import { useEffect, useState, type ReactNode } from "react";
import { ApiError } from "./api";
import {
  markMine,
  wholeShop,
  type ChatOfShop,
  type SentVideo,
  type SharedLinkRow,
  type Watcher,
  type WatcherStep,
  type WholeShop,
} from "./activityApi";
import {
  ACTIVITY_REFRESH_MS,
  clock,
  dayAndMinute,
  fullTime,
  seenAgo,
  StepsStrip,
  When,
} from "./activityParts";
import { ChatLink } from "./ChatLink";
import { NoteBox } from "./NoteBox";
import { askForEmail } from "./outreachApi";
import { ReplyPile } from "./ReplyPile";
import { sessionTitle } from "./sessionTitle";
import { ShopStoryView } from "./ShopStory";
import { OpenThread } from "./ShopThread";
import { TimelineRows } from "./TimelineRow";
import { WatchBar } from "./WatchBar";

/** Everything about one shop, beside staff's list of them: the videos it was sent with every
 * person who opened each, its chats, its emails, its steps in the app, and what can't be told. */
export function ShopPanel({
  shopKey,
  back,
  onBack,
  onOpenChat,
  onOpenTimeline,
  onToSend,
  onChanged,
}: {
  shopKey: string;
  /** What the way back says: "Back to shops". */
  back: string;
  onBack: () => void;
  onOpenChat: (sessionId: string) => void;
  /** Shows all an account did in the app, in this panel's place, at the moment `at`. */
  onOpenTimeline: (account: number, at?: string) => void;
  onToSend: () => void;
  /** Something here changes the list too. */
  onChanged: () => void;
}) {
  const [found, setFound] = useState<WholeShop | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Counts up to read again at once.
  const [asked, setAsked] = useState(0);

  useEffect(() => {
    let stale = false;
    const load = () =>
      wholeShop(shopKey)
        .then((one) => {
          if (stale) return;
          setFound(one);
          setError(null);
        })
        .catch((e: unknown) => {
          if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load this shop.");
        });
    void load();
    const timer = window.setInterval(() => void load(), ACTIVITY_REFRESH_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [shopKey, asked]);

  function changed() {
    setAsked((times) => times + 1);
    onChanged();
  }

  const mark = (row: SharedLinkRow, mine: boolean) =>
    void markMine(row.id, mine)
      .then(changed)
      .catch((e: unknown) =>
        setError(e instanceof ApiError ? e.message : "Couldn't mark the row."),
      );

  return (
    <section className="activity-timeline" aria-label={found?.name ?? "This shop"}>
      <button type="button" className="text-button activity-back tap-area" onClick={onBack}>
        {back}
      </button>
      {error && (
        <p role="alert" className="activity-error">
          {error}
        </p>
      )}
      {found === null ? (
        !error && (
          <p className="invite-dialog-text" role="status">
            Getting everything about it...
          </p>
        )
      ) : (
        <div className="activity-rows shop-panel">
          <Head found={found} onOpenChat={onOpenChat} onMoved={changed} />
          {found.story && (
            <ShopStoryView
              story={found.story}
              noPerson={found.no_person}
              onOpenChat={onOpenChat}
              onOpenTimeline={(at) => found.account !== null && onOpenTimeline(found.account, at)}
            />
          )}
          {found.ask && (
            <WriteToIt shop={found.name} ask={found.ask} onToSend={onToSend} onAsked={changed} />
          )}
          <Videos found={found} onMark={mark} />
          <OwnLinks videos={found.own_videos} />
          <InTheApp found={found} onOpenTimeline={onOpenTimeline} />
          {(found.link_page_rows ?? []).length > 0 && (
            <>
              <h4>On its own link's page</h4>
              <TimelineRows
                label="On its own link's page"
                rows={found.link_page_rows!}
                person={null}
                onOpenChat={onOpenChat}
              />
            </>
          )}
          <h4>What we can't know</h4>
          <ul className="shop-cant-know">
            {found.cant_know.map((words) => (
              <li key={words}>{words}</li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function Head({
  found,
  onOpenChat,
  onMoved,
}: {
  found: WholeShop;
  onOpenChat: (sessionId: string) => void;
  onMoved: () => void;
}) {
  return (
    <>
      <div>
        <h3 className="activity-shop-name">{found.name}</h3>
        {found.email && found.email !== found.name && <p className="shops-quiet">{found.email}</p>}
        {found.reason && <p className="shops-warn">{found.reason}</p>}
        {found.shop?.switched_off && <p className="shops-quiet">Its own link is switched off</p>}
      </div>
      {found.threads.map((thread) => (
        <div key={thread.url || thread.from} className="shop-thread">
          <span className="shops-quiet">
            You wrote to {thread.wrote_to} · {thread.from}
          </span>
          {thread.reply && (
            <ReplyPile
              key={thread.reply.id}
              shop={found.name}
              reply={thread.reply}
              neverWrite={thread.never_write}
              bare
              onMoved={onMoved}
            />
          )}
          <OpenThread shop={found.name} url={thread.url || null} />
          {thread.letter && (
            <span className="shops-quiet">
              Answered {thread.letter.letter}, <When at={thread.letter.at} />: “{thread.letter.says}
              ”
            </span>
          )}
        </div>
      ))}
      {found.made_chats.length + found.own_chats.length > 0 && (
        <p className="activity-row-links">
          {found.made_chats.map((chat) => (
            <Chat key={chat.id} chat={chat} onOpenChat={onOpenChat}>
              {found.reason
                ? "Open the chat"
                : found.made_chats.length === 1
                  ? "Open the chat you made for it"
                  : `Open the chat you made “${sessionTitle(chat, { staff: true })}”`}
            </Chat>
          ))}
          {found.own_chats.map((chat) => (
            <Chat key={chat.id} chat={chat} onOpenChat={onOpenChat}>
              Open their own chat “{sessionTitle(chat, { staff: true })}”
            </Chat>
          ))}
        </p>
      )}
    </>
  );
}

/** Has an email written to the shop from staff's words, or says why there is no box for it. */
function WriteToIt({
  shop,
  ask,
  onToSend,
  onAsked,
}: {
  shop: string;
  ask: NonNullable<WholeShop["ask"]>;
  onToSend: () => void;
  onAsked: () => void;
}) {
  const [failed, setFailed] = useState<string | null>(null);

  async function send(text: string): Promise<boolean> {
    setFailed(null);
    try {
      await askForEmail(ask.thread, text);
    } catch (e) {
      setFailed(e instanceof ApiError ? e.message : "That didn't work. Try again.");
      return false;
    }
    onAsked();
    return true;
  }

  return (
    <>
      <h4>{ask.state === "ask" ? "What should this email do?" : "Write to it"}</h4>
      {ask.state === "ask" ? (
        <NoteBox
          label={`What should this email to ${shop} do?`}
          hint="e.g. “ask what looked wrong, offer a new ad”"
          button="Write it"
          onSend={send}
        />
      ) : ask.state === "waiting" ? (
        <p className="shops-quiet">
          Its email waits on To send.{" "}
          <button type="button" className="to-send-more tap-area" onClick={onToSend}>
            Open To send
          </button>
        </p>
      ) : (
        <p className="shops-quiet">This shop said no, so it gets no email.</p>
      )}
      {failed && (
        <p role="alert" className="activity-error">
          {failed}
        </p>
      )}
    </>
  );
}

function Chat({
  chat,
  onOpenChat,
  children,
}: {
  chat: ChatOfShop;
  onOpenChat: (sessionId: string) => void;
  children: ReactNode;
}) {
  if (chat.hidden) return <span>The chat “{sessionTitle(chat, { staff: true })}” was deleted</span>;
  return (
    <ChatLink id={chat.id} onOpen={onOpenChat}>
      {children}
    </ChatLink>
  );
}

type Mark = (row: SharedLinkRow, mine: boolean) => void;

function Videos({ found, onMark }: { found: WholeShop; onMark: Mark }) {
  const several = new Set(found.videos.map((video) => video.chat.id)).size > 1;
  return (
    <>
      <h4>
        Videos you sent
        {found.videos.length > 0 && ` · ${found.videos.length}`}
        {found.emailed_at && ` · emailed ${dayAndMinute(found.emailed_at)}`}
      </h4>
      {found.follow_up_at && (
        <p className="activity-quiet">
          Automatic follow-up sent {dayAndMinute(found.follow_up_at)}
        </p>
      )}
      {found.videos.length === 0 && <p className="activity-quiet">No video sent.</p>}
      {found.videos.map((video) => (
        <Video key={video.id} video={video} nameChat={several} onMark={onMark} />
      ))}
    </>
  );
}

/** One video we sent. One nobody opened is a single line until it is pressed. */
function Video({
  video,
  nameChat,
  onMark,
}: {
  video: SentVideo;
  /** The shop's videos come from more than one chat, so two can both be "Ad 1". */
  nameChat: boolean;
  onMark: Mark;
}) {
  const [unfolded, setUnfolded] = useState<boolean | null>(null);
  const open = unfolded ?? video.opened;
  const facts = [
    video.length !== null && clock(video.length),
    video.said,
    nameChat && sessionTitle(video.chat, { staff: true }),
  ].filter(Boolean);
  return (
    <section className="shop-video" aria-label={video.name}>
      <div className="shop-video-head">
        {open &&
          (video.file ? (
            <video
              src={video.file}
              aria-label={`${video.name}, the video`}
              controls
              playsInline
              preload="metadata"
            />
          ) : null)}
        <div className="shop-video-words">
          <p>
            <strong>{video.name}</strong>
            <span className="shops-quiet"> · {facts.join(" · ")}</span>{" "}
            <Unfold open={open} onPress={() => setUnfolded(!open)}>
              {open ? "Close" : "Open"}
            </Unfold>
          </p>
          {open && !video.file && <p className="shops-quiet">The video file is no longer kept.</p>}
          {open && (
            <p className="activity-row-links">
              {video.works ? (
                <a className="tap-area" href={video.page} target="_blank" rel="noreferrer">
                  Open the page they saw ↗
                </a>
              ) : (
                <span>Its link no longer works</span>
              )}
            </p>
          )}
          {video.not_recorded && <p className="shops-quiet">{video.not_recorded}</p>}
        </div>
      </div>
      {open && (
        <>
          {video.people.map((person) => (
            <Person key={person.name} person={person} onMark={onMark} />
          ))}
          {video.not_told_apart && (
            <div className="shop-person">
              <p className="shops-quiet">{video.not_told_apart.words}</p>
              <DoneRows rows={video.not_told_apart.rows} onMark={onMark} />
            </div>
          )}
          {video.mine.length > 0 && (
            <div className="shop-person">
              <Folded words={`Marked as you (${video.mine.length})`}>
                <DoneRows rows={video.mine} mine onMark={onMark} />
              </Folded>
            </div>
          )}
        </>
      )}
    </section>
  );
}

function Person({ person, onMark }: { person: Watcher; onMark: Mark }) {
  const { who, answer } = person;
  // Each step says its day only when it is another than the step before it.
  const times: (string | null)[] = [];
  let before: string | null = null;
  for (const step of person.steps) {
    times.push(step.at && dayAndMinute(step.at, before));
    before = step.at ?? before;
  }
  return (
    <div className="shop-person" role="group" aria-label={person.name}>
      <p className="shop-person-name">
        <span>
          <strong>{person.name}</strong>
          <span className="shops-quiet">
            {[person.device, person.browser].filter(Boolean).map((one) => ` · ${one}`)}
          </span>
        </span>
        {who && (
          <span className="shop-person-who" data-tone={who.sure ? "green" : "grey"}>
            {who.words}
          </span>
        )}
      </p>
      <ol className="shop-steps" aria-label={`Steps of ${person.name}`}>
        {person.steps.map((step, index) => (
          <Step key={step.key} step={step} time={times[index]} />
        ))}
      </ol>
      {answer && (
        <p className="shop-answer">
          <strong>{answer.words}</strong>
          {answer.text && ` · “${answer.text}”`}
        </p>
      )}
      <Folded words="Every row">
        <DoneRows rows={person.rows} onMark={onMark} />
      </Folded>
    </div>
  );
}

function Step({ step, time }: { step: WatcherStep; time: string | null }) {
  const said = step.words ?? time ?? (step.state === "unknown" ? "?" : "No");
  return (
    <li
      data-state={step.state}
      data-warn={step.warn || undefined}
      title={step.at ? fullTime(step.at) : undefined}
    >
      <span className="shop-step-label">{step.label}</span>
      <span className="shop-step-said">
        {said}
        <WatchBar furthest={step.furthest} length={step.length} />
      </span>
    </li>
  );
}

function DoneRows({
  rows,
  mine = false,
  onMark,
}: {
  rows: SharedLinkRow[];
  /** They are staff's own, to be taken back. */
  mine?: boolean;
  onMark: Mark;
}) {
  return (
    <ul className="shop-rows">
      {rows.map((row) => (
        <li key={row.id}>
          <When at={row.at} />
          <span>{[row.what, row.device, row.browser].filter(Boolean).join(" · ")}</span>
          <button type="button" className="text-button tap-area" onClick={() => onMark(row, !mine)}>
            {mine ? "Undo" : "This was me"}
          </button>
        </li>
      ))}
    </ul>
  );
}

function Folded({ words, children }: { words: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Unfold open={open} onPress={() => setOpen(!open)}>
        {words}
      </Unfold>
      {open && children}
    </>
  );
}

function Unfold({
  open,
  onPress,
  children,
}: {
  open: boolean;
  onPress: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      className="text-button shop-unfold tap-area"
      aria-expanded={open}
      onClick={onPress}
    >
      {children} <span aria-hidden="true">{open ? "▴" : "▾"}</span>
    </button>
  );
}

function OwnLinks({ videos }: { videos: WholeShop["own_videos"] }) {
  if (videos.length === 0) return null;
  return (
    <>
      <h4>Links to this shop's own ads</h4>
      <div className="activity-table-scroll">
        <table className="activity-table" aria-label="Links to this shop's own ads">
          <thead>
            <tr>
              <th>Video</th>
              <th>Made</th>
              <th>People</th>
              <th>Plays</th>
              <th>Watched</th>
              <th>Downloads</th>
            </tr>
          </thead>
          <tbody>
            {videos.map((video) => (
              <tr key={video.id}>
                <td>{video.name}</td>
                <td>{dayAndMinute(video.made_at)}</td>
                <td>{video.people}</td>
                <td>{video.plays}</td>
                <td>{video.watched}</td>
                <td>{video.downloads}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function InTheApp({
  found,
  onOpenTimeline,
}: {
  found: WholeShop;
  onOpenTimeline: (account: number) => void;
}) {
  const { person, account } = found;
  return (
    <>
      <h4>In the app</h4>
      {person === null ? (
        <p className="activity-quiet">{found.no_person}</p>
      ) : (
        <>
          <p className="activity-person-facts">
            {account === null ? (
              <span>Not started yet</span>
            ) : (
              <>
                <span>{person.email}</span>
                <span>{count(person.chats, "chat")}</span>
                <span>{count(person.ads_finished, "finished ad")}</span>
                {person.last_seen_at && <span>last seen {seenAgo(person.last_seen_at)}</span>}
                {person.device && <span>{person.device}</span>}
              </>
            )}
          </p>
          <StepsStrip person={person} />
          {account !== null && (
            <button
              type="button"
              className="text-button shop-timeline tap-area"
              onClick={() => onOpenTimeline(account)}
            >
              See everything they did in the app
            </button>
          )}
        </>
      )}
    </>
  );
}

function count(many: number, what: string): string {
  return `${many} ${what}${many === 1 ? "" : "s"}`;
}
