import { useEffect, useEffectEvent, useRef, useState } from "react";
import {
  INITIAL_SCENE_PLAN,
  answerPlanCard,
  getMessagesSince,
  revisionOf,
  sameScenePlan,
  sendMessage,
  pauseSession,
  startSession,
  type Attachment,
  type Message,
  type PlanCard,
  type PlanCardAnswer,
  type SendAs,
  type Sent,
  type StepLine,
} from "./api";
import { FinishedAd } from "./FinishedAd";
import { MorePhotosPanel, PagePanel } from "./PagePanel";
import { acceptedPastes, lastPastedPage, morePhotosWanted, pagePanel } from "./pagePanelState";
import { ScenePanel } from "./ScenePanel";
import { Working } from "./Working";
import { useSceneWork, type WatchClip } from "./sceneWork";
import { nextFollowing } from "./follow";
import { attachmentAd, isFinishedAd, messageAd } from "./scenes";
import { AttachmentView, attachmentLabel } from "./ChatAttachment";
import { ChatMessage } from "./ChatMessage";
import { NoticeRow, TriesView, groupNotices, joinStarts } from "./ChatNotices";
import { Composer } from "./Composer";
import { RepliesProvider } from "./Passages";
import { ArrowDownIcon, CloseIcon, CopyIcon, SidebarIcon, SparkIcon } from "./icons";

const POLL_EVERY_MS = 2000;

const SUGGESTIONS = [
  "Make a 15-second TikTok ad for a product page",
  "Show the price and a promo code on screen",
  "End with “Shop now”",
];

/** One session's chat: everything said so far, and the box for saying the next thing. Each poll
 * asks only for messages after the last one on screen, so nothing is skipped or shown
 * twice; the first poll asks from the start, which is how a session is reopened with its
 * whole history. Render it with `key={sessionId}` so another session starts empty. */
export function Chat({
  sessionId,
  title,
  titleSite,
  sidebarOpen,
  onShowSidebar,
  onSent,
  onTitleChanged,
  onMultipleAds,
  copiedFrom = null,
}: {
  sessionId: string | null;
  title: string | null;
  titleSite?: string;
  sidebarOpen: boolean;
  onShowSidebar: () => void;
  onSent: (sent: Sent) => void;
  onTitleChanged?: (sessionId: string, name: string) => void;
  onMultipleAds?: (sessionId: string | null) => void;
  /** For a copy just made, the name of the session it was copied from. */
  copiedFrom?: string | null;
}) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [pollError, setPollError] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [watch, setWatch] = useState<WatchClip | null>(null);
  const [chosenAd, setChosenAd] = useState<number | null>(null);
  // Whether the owner's pause holds, as the server last said: each poll, the pause button's
  // answer and each message sent say it.
  const [paused, setPaused] = useState(false);
  const [producerReadUpTo, setProducerReadUpTo] = useState<number | null>(null);
  const [pendingPastedPages, setPendingPastedPages] = useState<readonly number[]>([]);
  const [stepLine, setStepLine] = useState<StepLine | null>(null);
  const [taken, setTaken] = useState<readonly number[]>([]);
  const [copyNote, setCopyNote] = useState(copiedFrom);
  const lastSeq = useRef(0);
  const lastChange = useRef<number | null>(null);
  const removed = useRef(new Set<number>());
  const planSeen = useRef(INITIAL_SCENE_PLAN);
  const [scenePlan, setScenePlan] = useState(INITIAL_SCENE_PLAN);
  const thread = useRef<HTMLDivElement>(null);
  // A new session is made once, so a refused first message doesn't leave another empty
  // session behind on every retry.
  const started = useRef<string | null>(null);

  /** Adds what the page hasn't shown yet, in number order. Only a poll moves the
   * "everything up to here" mark (`lastSeq`): a message the owner just sent is shown at
   * once, but anything posted between the last poll and it still comes with the next poll.
   * A poll that was already on its way when a message was sent comes back holding that
   * message too, so a number already shown is left out. */
  function show(arrived: Message[], fromPoll: boolean, withdrawn: readonly number[] = []) {
    if (arrived.length === 0 && withdrawn.length === 0) return;
    if (fromPoll) lastSeq.current = Math.max(lastSeq.current, ...arrived.map(({ seq }) => seq));
    for (const seq of withdrawn) removed.current.add(seq);
    setMessages((shown) => {
      const current = new Map(shown.map((message) => [message.seq, message]));
      for (const seq of withdrawn) current.delete(seq);
      for (const message of arrived) {
        const already = current.get(message.seq);
        if (
          !removed.current.has(message.seq) &&
          (!already || (message.change ?? 0) > (already.change ?? 0))
        ) {
          current.set(message.seq, message);
        }
      }
      return [...current.values()].sort((a, b) => a.seq - b.seq);
    });
  }
  // Asks the server for what's new now, instead of at the next tick; set while polling runs.
  const pollNow = useRef<() => void>(() => {});
  const showTitle = useEffectEvent((id: string, name: string) => onTitleChanged?.(id, name));

  useEffect(() => {
    if (sessionId === null) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;

    // One poll at a time: asking again while one is on its way polls once more after it.
    let asking = false;
    let again = false;

    async function ask() {
      clearTimeout(timer);
      asking = true;
      try {
        const id = sessionId as string;
        let polled = await getMessagesSince(id, lastSeq.current, lastChange.current);
        if (stopped) return;
        const beforePlan = planSeen.current;
        if (!sameScenePlan(polled.scenePlan, beforePlan) && lastSeq.current > 0) {
          // Replanning changes which scene old messages refer to. Refresh their cards.
          polled = await getMessagesSince(id, 0, lastChange.current);
          if (stopped) return;
          const refreshed = polled.messages;
          const through = refreshed.at(-1)?.seq ?? 0;
          lastSeq.current = Math.max(lastSeq.current, through);
          for (const seq of polled.removed) removed.current.add(seq);
          setMessages((previous) => {
            const shown = new Map(previous.map((message) => [message.seq, message]));
            const revised = refreshed.map((message) => {
              const earlier = shown.get(message.seq);
              return earlier && (earlier.change ?? 0) > (message.change ?? 0) ? earlier : message;
            });
            return [...revised, ...previous.filter(({ seq }) => seq > through)].filter(
              ({ seq }) => !removed.current.has(seq),
            );
          });
          const afterPlan = polled.scenePlan;
          setWatch((watching) =>
            watching && revisionOf(beforePlan, watching.ad) !== revisionOf(afterPlan, watching.ad)
              ? null
              : watching,
          );
        } else {
          show(polled.messages, true, polled.removed);
        }
        if (polled.sessionName !== null) showTitle(id, polled.sessionName);
        lastChange.current = polled.change;
        if (!sameScenePlan(polled.scenePlan, beforePlan)) {
          planSeen.current = polled.scenePlan;
          setScenePlan(polled.scenePlan);
        }
        setPaused(polled.paused);
        setProducerReadUpTo(polled.producerReadUpTo);
        setPendingPastedPages(polled.pendingPastedPages);
        setStepLine(polled.stepLine);
        setTaken(polled.taken);
        setPollError(null);
      } catch {
        if (stopped) return;
        setPollError("Lost contact with the server. Still trying...");
      } finally {
        asking = false;
      }
      if (again) {
        again = false;
        ask();
      } else {
        timer = setTimeout(ask, POLL_EVERY_MS);
      }
    }

    pollNow.current = () => {
      if (asking) again = true;
      else ask();
    };
    ask();
    return () => {
      stopped = true;
      clearTimeout(timer);
      pollNow.current = () => {};
    };
  }, [sessionId]);

  // The thread follows the newest message, unless the reader has scrolled up to reread
  // something; then it stays put until they come back down. Pictures and videos that
  // finish loading make the thread taller, so growth is watched, not just new messages.
  const following = useRef(true);
  // The same, as state, for the down arrow that shows while the reader is scrolled up.
  const [scrolledUp, setScrolledUp] = useState(false);
  // Where the thread was at the last scroll event, or where the code last put it. Its own
  // scrolling is told apart from the reader's by this: a scroll event can land after more
  // has loaded below, which isn't the reader leaving the bottom; only scrolling up is.
  const placedAt = useRef(0);
  const toBottom = (el: HTMLElement) => {
    el.scrollTop = el.scrollHeight;
    placedAt.current = el.scrollTop;
  };
  useEffect(() => {
    const el = thread.current;
    if (!el) return;
    const nearBottom = () => el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    const onScroll = () => {
      following.current = nextFollowing({
        top: el.scrollTop,
        placedAt: placedAt.current,
        nearBottom: nearBottom(),
        following: following.current,
      });
      setScrolledUp(!following.current);
      placedAt.current = el.scrollTop;
    };
    el.addEventListener("scroll", onScroll);
    const grew = () => {
      if (following.current) toBottom(el);
    };
    const watcher = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(grew);
    if (el.firstElementChild) watcher?.observe(el.firstElementChild);
    // The thread itself gets shorter when something opens beside it, like the scene cards
    // above it on a phone; the newest message must stay in view then too.
    watcher?.observe(el);
    return () => {
      el.removeEventListener("scroll", onScroll);
      watcher?.disconnect();
    };
  }, []);
  useEffect(() => {
    const el = thread.current;
    if (el && following.current) toBottom(el);
  }, [messages.length]);
  /** The down arrow: glides to the newest message and follows it again. The glide's own
   * scroll events only move down, so they don't stop the following. */
  const backToBottom = () => {
    const el = thread.current;
    if (!el) return;
    following.current = true;
    setScrolledUp(false);
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  };

  /** Says something. The first message of a new session is what creates the session. A
   * button's message says what it is (`as`). */
  async function send(text: string, photos: File[], as: SendAs = {}) {
    const id = sessionId ?? (started.current ??= (await startSession()).id);
    const sent = await sendMessage(id, text, photos, as);
    setPaused(sent.session.paused ?? false);
    if (sessionId !== null) {
      show([sent.message], false);
      pollNow.current();
    }
    // A brand new session has no polling yet: opening it loads what was just said.
    onSent(sent);
  }

  /** Answers a plan card, and shows the owner's message saying what was chosen at once. */
  async function answerCard(card: number, answer: PlanCardAnswer) {
    const sent = await answerPlanCard(sessionId as string, card, answer);
    setPaused(sent.session.paused ?? false);
    show([sent.message], false);
    pollNow.current();
  }

  const empty = sessionId === null && messages.length === 0;
  const cardStates = planCardStates(messages);
  const cardAnswers = new Map(
    messages.flatMap((message) =>
      message.answers_plan_card && message.plan_card_answer
        ? [[message.answers_plan_card, message.plan_card_answer] as const]
        : [],
    ),
  );
  // A notice posted while the producer works doesn't mean it has answered, nor does a scene's
  // picture or clip shown as it is made: look past them.
  const lastSaid = [...messages]
    .reverse()
    .find((message) => message.role !== "notice" && message.step?.state !== "made");
  // A pasted page is code's to check before the producer hears of it, and one the app can't
  // use never reaches the producer: the page panel says what is happening meanwhile.
  const waitingOnAPaste =
    lastSaid?.pasted_page === true && !acceptedPastes(messages).has(lastSaid.seq);
  const producerHasTheFloor =
    sessionId !== null &&
    !waitingOnAPaste &&
    (lastSaid?.role === "user" || (lastSaid?.first_reply === true && stepLine !== null));
  const work = useSceneWork({
    sessionId,
    messages,
    watch,
    scenePlan,
    onSend: (text, attachments, ad) =>
      send(
        text,
        attachments.map(({ file }) => file),
        {
          ad,
          photoScenes: attachments
            .filter(({ file }) => !file.type.startsWith("video/"))
            .map(({ scene }) => scene),
          videoScenes: attachments
            .filter(({ file }) => file.type.startsWith("video/"))
            .map(({ scene }) => scene),
        },
      ),
  });
  const { cards } = work;
  const { multiAd } = work;
  useEffect(() => {
    onMultipleAds?.(multiAd ? sessionId : null);
  }, [multiAd, onMultipleAds, sessionId]);
  // A suggested note is a question to the owner: nothing runs until they answer, though their
  // last words are still the newest; a scene still being made means the run goes on.
  const waitingOnOwner =
    (work.waitingOnNotes && !cards.some((card) => card.making !== null)) ||
    [...cardStates.values()].includes("open");
  const pageAsk = pagePanel(messages);
  // Something to pause: the producer working, or a scene's picture or clip being made.
  const pausable =
    sessionId !== null &&
    !paused &&
    ((producerHasTheFloor && !waitingOnOwner) || cards.some((card) => card.making !== null));
  // The agent's turn runs while it has yet to answer the owner, or while a scene is still being
  // made after it has; it is timed from the owner's last message.
  const agentWorking =
    stepLine !== null ||
    (producerHasTheFloor && !waitingOnOwner) ||
    (sessionId !== null && !paused && cards.some((card) => card.making !== null));
  const turnStarted =
    [...messages].reverse().find((message) => message.role === "user")?.created_at ?? null;
  const pasted = lastPastedPage(messages);
  const unacceptedPaste = pasted && !acceptedPastes(messages).has(pasted.seq) ? pasted : null;
  // Rebuilding one ad leaves the latest finished player for each other ad in place.
  const newestAds = new Map<number, Attachment>();
  for (const message of messages) {
    for (const attachment of message.attachments) {
      if (isFinishedAd(message, attachment)) {
        newestAds.set(attachmentAd(message, attachment), attachment);
      }
    }
  }
  const withScenes = [...work.byAd.values()].filter(({ cards }) => cards.length > 0);
  const lacksCutMap = (ad: number) =>
    revisionOf(scenePlan, ad) > 0 && !newestAds.get(ad)?.scene_times?.length;
  // Each finished ad has its own scene list. The panel remains available while any ad works.
  const inProgress = withScenes.find(
    ({ ad, cards }) => !newestAds.has(ad) || lacksCutMap(ad) || cards.some((card) => card.busy),
  );
  const panel = inProgress && (withScenes.find(({ ad }) => ad === chosenAd) ?? inProgress);
  const attachmentView = (message: Message, attachment: Attachment, index: number) => {
    const ad = attachmentAd(message, attachment);
    const label = work.multiAd ? `Ad ${ad}` : "Your ad";
    const adWork = work.byAd.get(ad);
    return attachment === newestAds.get(ad) && adWork && !lacksCutMap(ad) ? (
      <FinishedAd
        key={attachment.position}
        attachment={attachment}
        label={label}
        work={adWork}
        watch={!panel && watch?.ad === ad ? watch : null}
      />
    ) : (
      <AttachmentView
        key={attachment.position}
        attachment={attachment}
        role={message.role}
        label={attachmentLabel(message, attachment, index, work.multiAd)}
        cover={covers.get(attachment)?.url}
        finishedLabel={isFinishedAd(message, attachment) ? label : null}
      />
    );
  };
  const covers = new Map(
    cards.flatMap((card) => card.clips.map((clip) => [clip.file, clip.picture])),
  );

  const watchNotice = (message: Message, target: NonNullable<Message["watch"]>) => {
    const ad = messageAd(message);
    setChosenAd(ad);
    setWatch((was) => ({ ad, ...target, request: (was?.request ?? 0) + 1 }));
  };
  const noticeView = (message: Message) => (
    <NoticeRow message={message} attachmentView={attachmentView} onWatch={watchNotice} />
  );

  const chat = (
    <section className="chat">
      <header className="chat-top">
        {!sidebarOpen && (
          <button className="icon-button" onClick={onShowSidebar} aria-label="Show sessions">
            <SidebarIcon />
          </button>
        )}
        <span className="chat-title">
          {title ?? (sessionId ? "Untitled" : "New session")}
          {titleSite && <span className="chat-title-site"> · {titleSite}</span>}
        </span>
      </header>
      {copyNote !== null && (
        <div className="copy-note" role="status">
          <CopyIcon size={14} />
          <span>
            This is a copy of “{copyNote}”. Notes you send here leave the original as it was.
          </span>
          <button className="icon-button" onClick={() => setCopyNote(null)} aria-label="Dismiss">
            <CloseIcon />
          </button>
        </div>
      )}

      <div className="chat-body">
        <div className="chat-main">
          <div className="thread" ref={thread}>
            <div className="thread-inner">
              {pollError && (
                <p role="status" className="notice info thread-notice">
                  {pollError}
                </p>
              )}

              {empty && (
                <div className="hero">
                  <span className="hero-mark">
                    <SparkIcon size={26} />
                  </span>
                  <h1>What are we making today?</h1>
                  <p>
                    Paste a product link and say what the ad should do. The agent reads the page,
                    plans the scenes and hands you a finished video.
                  </p>
                  <div className="suggestions">
                    {SUGGESTIONS.map((suggestion) => (
                      <button
                        key={suggestion}
                        className="suggestion"
                        onClick={() =>
                          setDraft((was) => (was ? `${was} ${suggestion}` : suggestion))
                        }
                      >
                        {suggestion}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              <ol aria-label="Conversation" className="messages">
                {groupNotices(joinStarts(messages.filter(shown), work.multiAd)).map((entry) => {
                  if (Array.isArray(entry)) {
                    return (
                      <li key={entry[0].seq} className="message notice-message notice-routine">
                        <ul role="list" aria-label="Routine notices" className="notice-list">
                          {entry.map((message) => (
                            <li key={message.seq} className="notice-list-item">
                              {noticeView(message)}
                            </li>
                          ))}
                        </ul>
                      </li>
                    );
                  }
                  const message = entry;
                  return message.tries ? (
                    <li key={message.seq} className="message notice-message">
                      <TriesView text={message.text} tries={message.tries} />
                    </li>
                  ) : message.role === "notice" ? (
                    <li key={message.seq} className="message notice-message notice-action">
                      {noticeView(message)}
                    </li>
                  ) : (
                    <ChatMessage
                      key={message.seq}
                      message={message}
                      sessionId={sessionId}
                      attachmentView={attachmentView}
                      cardStates={cardStates}
                      cardAnswers={cardAnswers}
                      answerCard={answerCard}
                      producerReadUpTo={producerReadUpTo}
                      pendingPastedPages={pendingPastedPages}
                      taken={taken}
                      onEdited={(edited) => {
                        if (edited) show([edited], false);
                        else show([], false, [message.seq]);
                      }}
                      onRefresh={() => pollNow.current()}
                    />
                  );
                })}
              </ol>

              {producerHasTheFloor && waitingOnOwner && (
                <div className="working-waiting" aria-live="polite">
                  Waiting for your answer
                </div>
              )}
              {agentWorking && <Working cards={cards} since={turnStarted} stepLine={stepLine} />}
            </div>
          </div>

          <div className="composer-wrap">
            {scrolledUp && (
              <button
                type="button"
                className="to-bottom"
                aria-label="Scroll to the newest message"
                title="Scroll to the newest message"
                onClick={backToBottom}
              >
                <ArrowDownIcon size={20} />
              </button>
            )}
            {pageAsk && (
              <PagePanel
                sessionId={sessionId as string}
                state={pageAsk}
                lastPasted={unacceptedPaste}
                onDone={(text, photos) => send(text, photos, { pastedPage: true })}
              />
            )}
            {!pageAsk && morePhotosWanted(messages) && (
              <MorePhotosPanel
                onSend={(photos) => send("Here are more photos.", photos)}
                onGoAhead={() => send("Go ahead with this photo.", [])}
              />
            )}
            <Composer
              thread={thread}
              text={draft}
              onChange={setDraft}
              onSend={send}
              onPause={
                pausable
                  ? async () => {
                      await pauseSession(sessionId as string);
                      setPaused(true);
                    }
                  : undefined
              }
              working={agentWorking}
              placeholder={
                sessionId === null
                  ? "Paste a product link and describe the ad you want..."
                  : "Write a message…"
              }
            />
          </div>
        </div>
        {panel && (
          <ScenePanel
            finished={newestAds.has(panel.ad)}
            watch={watch?.ad === panel.ad ? watch : null}
            work={panel}
            adChoices={
              work.multiAd
                ? { numbers: withScenes.map(({ ad }) => ad), onSelect: setChosenAd }
                : undefined
            }
          />
        )}
      </div>
    </section>
  );
  return <RepliesProvider messages={messages}>{chat}</RepliesProvider>;
}

/** How each plan card stands, by its id, from the whole chat rather than from when its
 * message was read: answered once the owner's answer to it is in the chat, replaced once a
 * newer card is, open otherwise. */
export function planCardStates(messages: Message[]): Map<number, PlanCard["state"]> {
  const answered = new Set(messages.map((message) => message.answers_plan_card).filter(Boolean));
  const cards = messages.flatMap((message) => (message.plan_card ? [message.plan_card] : []));
  return new Map(
    cards.map((card, index) => [
      card.id,
      answered.has(card.id) || card.state === "answered"
        ? "answered"
        : index < cards.length - 1 || card.state === "replaced"
          ? "replaced"
          : "open",
    ]),
  );
}

/** Whether the chat shows a message. A notice with no words and nothing carried only tells a
 * scene's card how its step ended (a step not made is the developer's to know, not the
 * owner's), so it isn't shown. */
export function shown(message: Message): boolean {
  return !(
    message.role === "notice" &&
    !message.text &&
    message.attachments.length === 0 &&
    !message.tries
  );
}
