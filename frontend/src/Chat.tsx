import { useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from "react";
import {
  INITIAL_SCENE_PLAN,
  ChatGone,
  LimitReachedError,
  type FreeAdsLimit,
  answerPlanCard,
  askForMoreAds,
  changePlanCard,
  checkCard,
  startCardPage,
  startPayPage,
  getMessagesSince,
  revisionOf,
  sameScenePlan,
  savePlanCardDraft,
  sendMessage,
  pauseSession,
  startSession,
  type Attachment,
  openOtherProduct,
  type Message,
  type OtherProduct,
  type CardState,
  type PlanCard,
  type PlanCardAnswer,
  type PlanCardChanges,
  type PlanCardDraft,
  type SendAs,
  type Sent,
  type StepLine,
  type AdOnScreen,
  type AdsWait,
  type ShopOffer,
  type StaffStatus,
} from "./api";
import { AdsPanel, type EarlierAsk, type PanelAd, type PanelJump } from "./AdsPanel";
import { useChatDevNote } from "./DevNotes";
import { LatestVersionsBox, ideaTitles } from "./FinishedAd";
import { OtherIdeas, changeIdeaText, ideasLeft, makeIdeaText, type IdeaAsks } from "./PlanCard";
import { latestVersions, onlyInBox } from "./latestVersions";
import { MarkFixPanel, type MarkFixSource } from "./MarkFixPanel";
import { MorePhotosPanel, PagePanel } from "./PagePanel";
import { acceptedPastes, lastPastedPage, morePhotosWanted, pagePanel } from "./pagePanelState";
import { WaitBox, sameAdsWait } from "./WaitBox";
import { Working } from "./Working";
import { IdeasWaitSteps } from "./IdeasWaitSteps";
import { PlanCardWriting } from "./PlanCardWriting";
import { useIdeasWait } from "./ideasWait";
import type { OwnerWait } from "./ownerWait";
import { usePostQuestion } from "./postQuestion";
import { useFixPointer } from "./fixPointer";
import { useSceneWork, type SceneAsk, type WatchClip } from "./sceneWork";
import { QUESTION_SHOWN, cardArrivalTop, nextFollowing, questionTop } from "./follow";
import { attachmentAd, isFinishedAd, messageAd } from "./scenes";
import { AttachmentView, attachmentFix, attachmentLabel } from "./ChatAttachment";
import { ChatMessage } from "./ChatMessage";
import { NoticeRow, TriesView, groupNotices, joinStarts } from "./ChatNotices";
import { Composer } from "./Composer";
import { AskForMoreAds, LimitStop, OpenOfferPage } from "./FreeAdsStop";
import { goTo } from "./goTo";
import { OpenOtherProduct } from "./OtherProductCard";
import { PictureProgressFrames } from "./PictureProgress";
import { initialPictureActivity, updatePictureActivity } from "./pictureProgress";
import { RepliesProvider } from "./Passages";
import {
  FixStatusPill,
  NO_STATUSES,
  type StatusesChange,
  NotesButton,
  NotesPanel,
  notesOpenAtFirst,
  rememberNotesOpen,
  useStaffNote,
} from "./StaffNotes";
import { NARROW, ONE_PANEL, screenIs, useScreenIs } from "./screenRoom";
import { isTouchScreen } from "./touchScreen";
import { ShopEmailLine, ShopPill, useChatShop } from "./ChatShop";
import { UNTITLED } from "./sessionTitle";
import { ArrowDownIcon, CloseIcon, CopyIcon, SidebarIcon } from "./icons";

const POLL_EVERY_MS = 2000;

const SUGGESTIONS = ["Make a 15-second TikTok ad for a product page"];

/** One session's chat: everything said so far, and the box for saying the next thing. Each poll
 * asks only for messages after the last one on screen, so nothing is skipped or shown
 * twice; the first poll asks from the start, which is how a session is reopened with its
 * whole history. Render it with `key={sessionId}` so another session starts empty. */
export function Chat({
  sessionId,
  title,
  titleSite,
  sidebarOpen,
  onRightPanel,
  onShowSidebar,
  onSent,
  onTitleChanged,
  onMultipleAds,
  onWaitingChanged,
  onAdsReady,
  onGone,
  onFinishedAdShown,
  copiedFrom = null,
  someoneElses = false,
  backFromCard = false,
  onCardChecked,
  onSetPassword,
  onLimitChanged,
  staff = false,
  fixStatuses = NO_STATUSES,
  staffStatuses = [],
  onFixStatusesChanged,
  onStaffStatusesChanged,
  onToSend,
  onOpenChat,
  onNewChat,
  onActivity,
  back,
  startWith = "",
  onTyped,
  openAt = null,
}: {
  sessionId: string | null;
  title: string | null;
  titleSite?: string;
  sidebarOpen: boolean;
  /** Whether the ads or the staff notes show beside the chat. */
  onRightPanel?: (open: boolean) => void;
  onShowSidebar: () => void;
  onSent: (sent: Sent) => void;
  onTitleChanged?: (sessionId: string, name: string) => void;
  onMultipleAds?: (sessionId: string | null) => void;
  /** Whether the open chat shows "Waiting for your answer", so its row and the tab agree. */
  onWaitingChanged?: (sessionId: string, waiting: boolean) => void;
  /** The ads whose finished videos a poll brought while the browser tab was hidden, so the
   * tab can call the owner back. Never the ads a chat already had when it was opened. */
  onAdsReady?: (sessionId: string, ads: number[]) => void;
  /** The server has this chat no more (deleted in another tab, say): the app leaves it. */
  onGone?: (sessionId: string) => void;
  /** A finished ad is in the chat, shown on opening or just arrived. */
  onFinishedAdShown?: (sessionId: string) => void;
  /** For a copy just made, the name of the session it was copied from. */
  copiedFrom?: string | null;
  /** Staff only: a dev-note link opened this chat at one ad and version (spec #1974). */
  openAt?: AdOnScreen | null;
  /** Staff reading a shop's chat: only its owner can ask for more ads, so no Ask button. */
  someoneElses?: boolean;
  /** The shop owner just came back to this chat, or to the new-chat page, from Stripe's
   * card or pay page (spec #1544, ticket #1585). */
  backFromCard?: boolean;
  /** The check on the way back from Stripe answered. */
  onCardChecked?: () => void;
  /** Opens "Set a password"; given only while the account can set its first one (#2026). */
  onSetPassword?: () => void;
  /** The account's limit as this chat last heard it, for the chat list's free-ads meter.
   * Never told the limit of a chat that isn't the signed-in person's own. */
  onLimitChanged?: (limit: FreeAdsLimit) => void;
  /** A staff account: it sees the chat's private notes button and panel (#1749). */
  staff?: boolean;
  /** The id of staff's status on this chat, as the chat list holds it (#1749). */
  fixStatuses?: number[];
  /** Every status staff can put on a chat. */
  staffStatuses?: StaffStatus[];
  onFixStatusesChanged?: (sessionId: string, picked: number[]) => void;
  onStaffStatusesChanged?: (change: StatusesChange) => void;
  /** Staff only: opens To send. */
  onToSend?: () => void;
  onOpenChat?: (sessionId: string) => void;
  /** Goes to a chat the app opened for another product, which the chat list may not have yet. */
  onNewChat?: (sessionId: string) => void;
  /** Staff only: opens Activity on a shop's account. */
  onActivity?: (person: number) => void;
  /** Staff only: the way back to the page this chat was opened from. */
  back?: { to: string; onPress: () => void };
  /** Words already in the message box of a new chat, not sent. */
  startWith?: string;
  /** What the message box holds, each time it changes. */
  onTyped?: (words: string) => void;
}) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [pollError, setPollError] = useState<string | null>(null);
  const [draft, setDraft] = useState(startWith);
  useEffect(() => {
    onTyped?.(draft);
  });
  // The ads panel on the right: whether it is open, the ad whose tab is chosen, and the
  // scene the app last asked the owner to look at.
  const [adsOpen, setAdsOpen] = useState(false);
  const [chosenAd, setChosenAd] = useState<number | null>(null);
  const [sceneAsk, setSceneAsk] = useState<SceneAsk | null>(null);
  const [earlierAsk, setEarlierAsk] = useState<EarlierAsk | null>(null);
  const [markFix, setMarkFix] = useState<{
    source: MarkFixSource;
    trigger: HTMLButtonElement;
  } | null>(null);
  // Staff's private notes on this chat (#1749): open or shut carries from chat to chat.
  const notesShown = staff && sessionId !== null;
  // The shop this chat is about, and where its email stands once staff set "Ready to send" on
  // it (ticket #2020).
  const shop = useChatShop(notesShown ? sessionId : null, fixStatuses.length > 0);
  const [notesOpen, setNotesOpen] = useState(() => notesOpenAtFirst() && !screenIs(NARROW));
  const note = useStaffNote(notesShown ? sessionId : null);
  // Staff's dev note on this chat's ads (spec #1974).
  const devNote = useChatDevNote(notesShown ? sessionId : null);
  // Zooming in can leave room for the chat alone: a panel open beside it is put away, not laid
  // over it, and comes back when there is room again. A touch screen gets here by being turned,
  // so its open panel stays in front of the owner.
  const narrow = useScreenIs(NARROW);
  const onePanel = useScreenIs(ONE_PANEL);
  const [wasNarrow, setWasNarrow] = useState(narrow);
  const [putAway, setPutAway] = useState(() => ({
    ads: false,
    notes: notesOpenAtFirst() && !notesOpen,
  }));
  // A fullscreen video widens the page only until it is left.
  if (narrow !== wasNarrow && document.fullscreenElement == null) {
    setWasNarrow(narrow);
    if (!narrow) {
      if (putAway.ads) setAdsOpen(true);
      if (putAway.notes) setNotesOpen(true);
      setPutAway({ ads: false, notes: false });
    } else if (!isTouchScreen()) {
      setPutAway({ ads: adsOpen, notes: notesOpen });
      setAdsOpen(false);
      setNotesOpen(false);
    }
  }
  const [panelJump, setPanelJump] = useState<PanelJump | null>(null);
  // Closed by the owner: a later finished ad doesn't open it again.
  const adsClosed = useRef(false);
  const requests = useRef(0);
  // Whether the owner's pause holds, as the server last said: each poll, the pause button's
  // answer and each message sent say it.
  const [paused, setPaused] = useState(false);
  // What the chat's owner may still start in it under the free ad limit, as the server last
  // said, or null while the chat isn't limited.
  const [freeAds, setFreeAds] = useState<FreeAdsLimit | null>(null);
  // The server's line once a card is saved, shown once, on the way back from Stripe.
  const [cardSavedLine, setCardSavedLine] = useState<string | null>(null);
  // Asked once under it, while the account has no password (#2026).
  const [askPassword, setAskPassword] = useState(false);
  // The ads the owner said not to make: they have no tab in the Your ads panel.
  const [dropped, setDropped] = useState<readonly number[]>([]);
  const [producerWorking, setProducerWorking] = useState(false);
  // Whether the server says the chat waits on the owner. Sending clears it at once; a poll
  // that set out before the owner's latest message can't bring it back.
  const [serverWaiting, setServerWaiting] = useState(false);
  const sends = useRef(0);
  // What the owner has done on each open Ideas card, as the card last told it: kept on the
  // server before their chat message goes, so a card that replaces it keeps their answers.
  const cardDrafts = useRef(new Map<number, PlanCardDraft>());
  // The newest message this page sent, for the gap before the first poll says what was read.
  const [sentSeq, setSentSeq] = useState(0);
  const [sceneCardVersion, setSceneCardVersion] = useState(0);
  const [producerReadUpTo, setProducerReadUpTo] = useState<number | null>(null);
  const [pendingPastedPages, setPendingPastedPages] = useState<readonly number[]>([]);
  const [stepLine, setStepLine] = useState<StepLine | null>(null);
  const [adsWait, setAdsWait] = useState<AdsWait | null>(null);
  const [ownerWait, setOwnerWait] = useState<OwnerWait | null>(null);
  const [pictureActivity, setPictureActivity] = useState(initialPictureActivity);
  const pictureKeys = useRef<readonly string[]>([]);
  const [taken, setTaken] = useState<readonly number[]>([]);
  const [copyNote, setCopyNote] = useState(copiedFrom);
  const lastSeq = useRef(0);
  const lastChange = useRef<number | null>(null);
  // Whether the account could download when the shown messages were given: the server gives a
  // finished ad's clean or preview address by it (spec #2083).
  const downloadOpen = useRef<boolean | undefined>(undefined);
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
  const leaveGone = useEffectEvent((id: string) => onGone?.(id));
  const showTitle = useEffectEvent((id: string, name: string) => onTitleChanged?.(id, name));

  /** Opens the ads panel on an ad, and on one of its scenes when the app asks about it. */
  function openAds(ad: number, scene: number | null = null, clip: number | null = null) {
    setChosenAd(ad);
    setAdsOpen(true);
    makeWayForAds();
    if (scene !== null) setSceneAsk({ ad, scene, clip, request: ++requests.current });
  }

  /** The app opens the ads panel by itself. Zoomed in to where the panel would cover the chat,
   * it waits for the pill, or for room beside the chat. */
  function bringAds(ad: number, scene: number | null = null) {
    if (!screenIs(NARROW) || isTouchScreen()) {
      openAds(ad, scene);
      return;
    }
    setChosenAd(ad);
    if (scene !== null) setSceneAsk({ ad, scene, clip: null, request: ++requests.current });
    if (!adsOpen) setPutAway((away) => ({ ...away, ads: true }));
  }

  /** The ads are opening where the notes may have no room beside them. The notes come back
   * once they do: only the owner's own press shuts them for good. */
  function makeWayForAds() {
    if (!notesOpen || !screenIs(NARROW)) return;
    note.saveNow();
    setNotesOpen(false);
    setPutAway((away) => ({ ...away, notes: true }));
  }

  /** A dev-note link: the ad's tab, on its video of that version. A version gone still opens
   * the ad. */
  function openAdAt({ ad, version }: AdOnScreen) {
    setChosenAd(ad);
    setAdsOpen(true);
    makeWayForAds();
    setPanelJump({ ad, version, request: ++requests.current });
  }

  /** Where only one right panel fits, opening one shuts the other. */
  function showNotes(open: boolean) {
    if (!open) note.saveNow();
    else if (screenIs(ONE_PANEL)) setAdsOpen(false);
    setPutAway((away) => ({ ...away, notes: false }));
    setNotesOpen(open);
    rememberNotesOpen(open);
  }

  function openMarkFix(source: MarkFixSource, trigger: HTMLButtonElement) {
    setMarkFix({ source, trigger });
  }

  /** What the panel does about messages a poll brought: opening a chat shows its ads at once
   * on a computer, on the scene the app still waits on the owner about if there is one;
   * later, a finished ad opens the panel unless the owner closed it, and a note the app
   * suggests or tries it shows open the panel on their scene. */
  const arrived = useEffectEvent((fresh: Message[], opening: boolean) => {
    // The app opened a chat for another product while its owner was here: they go with it. The
    // first, when it opened several.
    const moved = fresh.find(
      (message) => message.role === "notice" && message.other_product?.opened,
    )?.other_product?.opened;
    if (moved && !opening && !someoneElses && onNewChat) {
      onNewChat(moved);
      return;
    }
    const finished = fresh.flatMap((message) =>
      message.attachments
        .filter((attachment) => isFinishedAd(message, attachment))
        .map((attachment) => attachmentAd(message, attachment)),
    );
    if (finished.length > 0 && sessionId !== null) onFinishedAdShown?.(sessionId);
    // On opening, only a question the owner hasn't answered yet: nothing they sent after it.
    const answeredUpTo = opening
      ? (fresh.filter((message) => message.role === "user").at(-1)?.seq ?? 0)
      : 0;
    const asked = fresh
      .filter((message) => message.seq > answeredUpTo)
      .filter((message) => message.suggested_note || message.tries)
      .at(-1);
    const scene = asked?.suggested_note?.scene ?? asked?.tries?.scene;
    if (
      !opening &&
      finished.length > 0 &&
      sessionId !== null &&
      document.visibilityState === "hidden"
    )
      onAdsReady?.(sessionId, finished);
    if (opening && staff && openAt !== null) {
      openAdAt(openAt);
      return;
    }
    if (opening) {
      // On a phone, and where the notes already have the one place, the panel stays shut.
      const stayShut =
        (screenIs(NARROW) && isTouchScreen()) || (notesShown && notesOpen && screenIs(ONE_PANEL));
      if (asked && scene !== undefined) {
        // The ad gets its tab and the "Your ads" button even when the panel stays shut.
        setChosenAd(messageAd(asked));
        setSceneAsk({ ad: messageAd(asked), scene, clip: null, request: ++requests.current });
        if (!stayShut) bringAds(messageAd(asked), scene);
      } else if (finished.length > 0 && !stayShut) bringAds(finished.at(-1)!);
      return;
    }
    if (finished.length > 0 && !adsOpen && !adsClosed.current) bringAds(finished.at(-1)!);
    if (asked && scene !== undefined) bringAds(messageAd(asked), scene);
  });

  useEffect(() => {
    pictureKeys.current = [];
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
        const seen = lastSeq.current;
        const trackedPictures = pictureKeys.current;
        const sendsBefore = sends.current;
        let polled = await getMessagesSince(id, seen, lastChange.current, trackedPictures);
        if (stopped) return;
        const beforePlan = planSeen.current;
        const lockTurned = polled.freeAds?.download_open !== downloadOpen.current;
        if ((!sameScenePlan(polled.scenePlan, beforePlan) || lockTurned) && lastSeq.current > 0) {
          // Replanning changes which scene old messages refer to, and a card saved (or a charge
          // that failed) which file their finished ads are. Refresh their cards.
          polled = await getMessagesSince(id, 0, lastChange.current, trackedPictures);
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
          setSceneAsk((asked) =>
            asked && revisionOf(beforePlan, asked.ad) !== revisionOf(afterPlan, asked.ad)
              ? null
              : asked,
          );
        } else {
          show(polled.messages, true, polled.removed);
        }
        if (polled.sessionName !== null) showTitle(id, polled.sessionName);
        lastChange.current = polled.change;
        downloadOpen.current = polled.freeAds?.download_open;
        if (!sameScenePlan(polled.scenePlan, beforePlan)) {
          planSeen.current = polled.scenePlan;
          setScenePlan(polled.scenePlan);
        }
        arrived(
          polled.messages.filter(({ seq }) => seq > seen),
          seen === 0,
        );
        setLoaded(true);
        setPaused(polled.paused);
        setFreeAds((before) => (sameLimit(before, polled.freeAds) ? before : polled.freeAds));
        setDropped((before) => (sameNumbers(before, polled.dropped) ? before : polled.dropped));
        setProducerWorking(polled.producerWorking);
        setServerWaiting(polled.waitingOnOwner && sends.current === sendsBefore);
        setSceneCardVersion(polled.sceneCardVersion);
        setProducerReadUpTo(polled.producerReadUpTo);
        setPendingPastedPages(polled.pendingPastedPages);
        setStepLine(polled.stepLine);
        setAdsWait((before) => (sameAdsWait(before, polled.adsWait) ? before : polled.adsWait));
        setOwnerWait((before) =>
          before?.for === polled.ownerWait?.for ? before : polled.ownerWait,
        );
        pictureKeys.current = polled.pictureProgress.active.map(({ key }) => key);
        const observedAt = performance.now();
        setPictureActivity((previous) =>
          updatePictureActivity(previous, polled.pictureProgress, observedAt),
        );
        setTaken(polled.taken);
        setPollError(null);
      } catch (error) {
        if (stopped) return;
        if (error instanceof ChatGone) {
          // No next poll: every later one would answer the same.
          stopped = true;
          leaveGone(sessionId as string);
          return;
        }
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

  async function goToOther(product: OtherProduct) {
    if (sessionId === null) return;
    onNewChat?.(product.opened ?? (await openOtherProduct(sessionId, product.id)));
  }

  /** The owner answered: the chat no longer waits on them. */
  function ownerSent() {
    sends.current += 1;
    setServerWaiting(false);
  }

  /** Says something. The first message of a new session is what creates the session. A
   * button's message says what it is (`as`). */
  async function send(text: string, photos: File[], as: SendAs = {}) {
    const id = sessionId ?? (started.current ??= (await startSession()).id);
    ownerSent();
    let sent;
    try {
      sent = await sendMessage(id, text, photos, as);
    } catch (error) {
      // Refused by the money stop: the stop box says so, and the words stay in the box.
      if (error instanceof LimitReachedError) setFreeAds(error.limit);
      throw error;
    }
    setPaused(sent.session.paused ?? false);
    if (sessionId !== null) {
      setSentSeq(sent.message.seq);
      show([sent.message], false);
      pollNow.current();
    }
    // A brand new session has no polling yet: opening it loads what was just said.
    onSent(sent);
  }

  /** Sends the owner's words from the chat box. With an Ideas card open, the card's answers
   * so far are kept first; the message goes even when they can't be. */
  async function sendFromBox(text: string, photos: File[], as: SendAs = {}) {
    const card = openCard?.plan_card;
    const draft = card && cardDrafts.current.get(card.id);
    if (sessionId !== null && card && draft) {
      // The waiting line goes at once, not after the save.
      ownerSent();
      try {
        await savePlanCardDraft(sessionId, card.id, draft);
      } catch {
        // The answers stay on the page; the owner's message matters more.
      }
    }
    await send(text, photos, as);
  }

  // The limit is account-wide, so the chat list's meter follows what this chat hears.
  const limitChanged = useEffectEvent((limit: FreeAdsLimit) => onLimitChanged?.(limit));
  useEffect(() => {
    if (freeAds !== null && !someoneElses) limitChanged(freeAds);
  }, [freeAds, someoneElses]);

  const cardChecked = useEffectEvent(() => onCardChecked?.());
  // Back from Stripe's card or pay page: the card or payment is kept now, even before
  // Stripe's own call. On the new-chat page, the account's card is checked.
  useEffect(() => {
    if (!backFromCard || someoneElses) return;
    let stale = false;
    checkCard(sessionId)
      .then(({ savedLine, limit }) => {
        if (stale) return;
        setCardSavedLine(savedLine);
        // A month means the card or payment was kept, not only that Stripe's page was left.
        setAskPassword(Boolean(limit?.month));
        if (limit) setFreeAds(limit);
        pollNow.current();
        cardChecked();
      })
      .catch(() => {
        // The next poll still shows the card once Stripe's own call has kept it.
      });
    return () => {
      stale = true;
    };
  }, [backFromCard, sessionId, someoneElses]);

  /** Sends the browser to Stripe's card page, or its pay page after launch or a failed
   * charge; it comes back to this chat. */
  async function openOfferPage(kind: ShopOffer["kind"]) {
    const start = kind === "card" ? startCardPage : startPayPage;
    goTo(await start(sessionId as string));
  }

  /** Asks staff for more ads from this chat; the stop boxes then say it was asked. */
  async function askMoreAds() {
    const limit = await askForMoreAds(sessionId as string);
    if (limit) setFreeAds(limit);
  }

  /** A tap on an idea's button under an answered card posts the owner's own message. */
  const ideaAsks: IdeaAsks = { onMake: makeIdea, onChange: changeIdea };
  async function makeIdea(card: PlanCard, index: number) {
    await send(makeIdeaText(index, ideaTitle(card, index)), []);
  }
  async function changeIdea(card: PlanCard, index: number, words: string) {
    await send(changeIdeaText(index, ideaTitle(card, index), words), []);
  }

  /** Answers a plan card, and shows the owner's message saying what was chosen at once. */
  async function answerCard(card: number, answer: PlanCardAnswer) {
    ownerSent();
    let sent;
    try {
      sent = await answerPlanCard(sessionId as string, card, answer);
    } catch (error) {
      if (error instanceof LimitReachedError) setFreeAds(error.limit);
      throw error;
    }
    setPaused(sent.session.paused ?? false);
    setFreeAds(sent.session.ad_limit ?? null);
    setSentSeq(sent.message.seq);
    show([sent.message], false);
    pollNow.current();
  }

  /** Sends the owner's notes on named ideas, and shows their message at once. */
  async function changeCard(card: number, changes: PlanCardChanges) {
    ownerSent();
    let sent;
    try {
      sent = await changePlanCard(sessionId as string, card, changes);
    } catch (error) {
      if (error instanceof LimitReachedError) setFreeAds(error.limit);
      throw error;
    }
    setPaused(sent.session.paused ?? false);
    setSentSeq(sent.message.seq);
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
  // The clip a notice's link asks for, the same object between renders: the scene poll looks
  // for it until it lands.
  const watchedClip = sceneAsk?.clip != null ? (sceneAsk as WatchClip) : null;
  const work = useSceneWork({
    sessionId,
    messages,
    watch: watchedClip,
    scenePlan,
    sceneCardVersion,
    dropped,
  });
  const { cards } = work;
  const { multiAd } = work;
  useEffect(() => {
    onMultipleAds?.(multiAd ? sessionId : null);
  }, [multiAd, onMultipleAds, sessionId]);
  // A suggested note is a question to the owner: nothing runs until they answer, though their
  // last words are still the newest; a scene still being made means the run goes on.
  const makingScene = cards.some((card) => card.making !== null);
  const unansweredPlan = [...cardStates.values()].includes("open");
  // The newest answered Ideas card's ideas with no ad yet (spec #1634): each button posts the
  // owner's own message, which the agent reads like a typed one.
  const leftIdeas = ideasLeft(messages, cardStates, cardAnswers);
  const openCard = [...messages]
    .reverse()
    .find((message) => message.plan_card && cardStates.get(message.plan_card.id) === "open");
  // The open card is on hold while the agent works on something the owner sent after it: the
  // card folds and the working row shows. A message this page sent that the agent hasn't read
  // yet holds it too (the gap before a poll sees the turn), but an older unread message with
  // nothing running doesn't: a turn that never came would leave the card folded for good.
  const ownerLatest = [...messages]
    .reverse()
    .find((message) => message.role === "user" && !message.pasted_page);
  const cardOnHold =
    openCard !== undefined &&
    !paused &&
    ownerLatest !== undefined &&
    ownerLatest.seq > openCard.seq &&
    (producerWorking ||
      (sentSeq >= ownerLatest.seq &&
        (producerReadUpTo === null || producerReadUpTo < ownerLatest.seq)));
  // The open card to show from its top when it arrives; not while it's folded on hold.
  const cardToPlace = openCard && !cardOnHold ? openCard.plan_card!.id : null;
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
  /** Puts the thread at `top` and holds it there: growth below no longer pulls it down. */
  const placeAt = (el: HTMLElement, top: number) => {
    el.scrollTop = top;
    placedAt.current = el.scrollTop;
    following.current = false;
  };
  // An open Ideas card taller than the visible thread is shown from its top, once, when it
  // appears (spec #1677, ticket #1678). `cardSeen` is the last card that was looked at for
  // this; `cardHeld` the card the thread was placed at, so answering it follows again.
  const cardSeen = useRef<number | null>(null);
  const cardHeld = useRef<number | null>(null);
  // Where the thread was held: a reader who scrolls up from there gets the down arrow back.
  const heldAt = useRef(0);
  /** Whether the open card was just placed at the top; otherwise the thread follows as before. */
  const placeOpenCard = useEffectEvent((el: HTMLElement): boolean => {
    const id = cardToPlace;
    if (id === null || cardSeen.current === id) return false;
    const card = el.querySelector(`[data-plan-card="${id}"]`);
    if (!card) return false;
    const top = cardArrivalTop({
      following: following.current,
      cardTop: placeIn(el, card),
      cardHeight: card.getBoundingClientRect().height,
      viewHeight: el.clientHeight,
    });
    // A reader who scrolled up is never moved for this card. A card that fits is looked at
    // again as it grows, since its pictures can make it taller than the thread.
    if (!following.current) {
      cardSeen.current = id;
      return false;
    }
    if (top === null) return false;
    cardSeen.current = id;
    cardHeld.current = id;
    placeAt(el, top);
    heldAt.current = el.scrollTop;
    return true;
  });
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
      if (following.current) cardHeld.current = null;
      // Held at the open card, the newest message is the card itself: no down arrow.
      setScrolledUp(
        !following.current && (cardHeld.current === null || el.scrollTop < heldAt.current - 1),
      );
      placedAt.current = el.scrollTop;
    };
    el.addEventListener("scroll", onScroll);
    const grew = () => {
      if (!placeOpenCard(el) && following.current) toBottom(el);
    };
    // The card moved to another question: its "Question N of M" row is brought into view.
    const onQuestion = (event: Event) => {
      const row = event.target as HTMLElement;
      if (following.current) toBottom(el);
      const top = questionTop({
        rowTop: placeIn(el, row),
        rowHeight: row.getBoundingClientRect().height,
        viewTop: el.scrollTop,
        viewHeight: el.clientHeight,
      });
      if (top === null) return;
      cardHeld.current = Number(row.closest<HTMLElement>("[data-plan-card]")!.dataset.planCard);
      placeAt(el, top);
      heldAt.current = el.scrollTop;
    };
    el.addEventListener(QUESTION_SHOWN, onQuestion);
    const watcher = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(grew);
    if (el.firstElementChild) watcher?.observe(el.firstElementChild);
    // The thread itself gets shorter when something opens beside it, like the scene cards
    // above it on a phone; the newest message must stay in view then too.
    watcher?.observe(el);
    return () => {
      el.removeEventListener("scroll", onScroll);
      el.removeEventListener(QUESTION_SHOWN, onQuestion);
      watcher?.disconnect();
    };
  }, []);
  // Before the browser paints, so the thread never shows a frame at the wrong place.
  useLayoutEffect(() => {
    const el = thread.current;
    if (!el) return;
    // The card the thread was held at is answered or gone: the newest message leads again.
    if (cardHeld.current !== null && cardHeld.current !== cardToPlace) {
      cardHeld.current = null;
      following.current = true;
      setScrolledUp(false);
    }
    if (!placeOpenCard(el) && following.current) toBottom(el);
  }, [messages.length, cardToPlace]);
  /** The down arrow: glides to the newest message and follows it again. The glide's own
   * scroll events only move down, so they don't stop the following. */
  const backToBottom = () => {
    const el = thread.current;
    if (!el) return;
    following.current = true;
    setScrolledUp(false);
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  };

  // The server's word covers the rest (spec #1377): work on hold, an ad left unfinished.
  // Never with the working row: a step still showing outweighs it.
  const waitingOnOwner =
    !cardOnHold &&
    ((work.waitingOnNotes && !makingScene) ||
      unansweredPlan ||
      (serverWaiting && !paused && !makingScene && stepLine === null));
  // The open card scrolled out of sight: the waiting line offers a way back to it.
  const lastShown = [...messages].reverse().find(shown);
  const cardOutOfSight =
    waitingOnOwner &&
    openCard !== undefined &&
    lastShown !== undefined &&
    lastShown.seq !== openCard.seq;
  const tellWaiting = useEffectEvent((id: string, waiting: boolean) =>
    onWaitingChanged?.(id, waiting),
  );
  useEffect(() => {
    if (sessionId !== null) tellWaiting(sessionId, waitingOnOwner);
  }, [sessionId, waitingOnOwner]);
  const producerHasTheFloor = (producerWorking || cardOnHold) && !paused && !waitingOnOwner;
  const pageAsk = pagePanel(messages);
  // Something to pause: the producer working, or a scene's picture or clip being made.
  const pausable = sessionId !== null && !paused && (producerHasTheFloor || makingScene);
  // Scene and page work can continue after the Producer's turn ends. While paused nothing
  // shows as working, even a step still finishing: the paused line says so.
  const agentWorking = !paused && (stepLine !== null || producerHasTheFloor || makingScene);
  // The first ideas wait's live steps (spec #1567), asked for only while it runs.
  const ideasWait = useIdeasWait(sessionId, agentWorking && ownerWait?.for === "ideas");
  // Once the chat has its first Ideas card, the wait's held answer is never drawn again: one
  // card on screen at every moment.
  const firstCard = messages.find((message) => message.plan_card)?.plan_card?.id ?? null;
  const waitShown = firstCard === null ? ideasWait : null;
  // The card being written takes the live steps' place; the finished card takes its place.
  const writingCard = waitShown?.card ?? null;
  // The hand-over's card once its controls have faded in: no message has it.
  const HANDED_OVER = -1;
  const [handOver, setHandOver] = useState({
    wrote: false,
    card: null as number | null,
  });
  // `wrote`: the card being written was on screen when this chat last drew. The first card
  // takes its place only when it arrives straight after it.
  if (handOver.wrote && handOver.card === null && firstCard !== null) {
    setHandOver({ ...handOver, wrote: false, card: firstCard });
  } else if ((writingCard !== null) !== handOver.wrote) {
    setHandOver({ ...handOver, wrote: writingCard !== null });
  }
  const turnStarted =
    [...messages].reverse().find((message) => message.role === "user")?.created_at ?? null;
  const pasted = lastPastedPage(messages);
  const unacceptedPaste = pasted && !acceptedPastes(messages).has(pasted.seq) ? pasted : null;
  // Each ad's finished videos, oldest first, and the ad finished last.
  const videos = new Map<number, PanelAd["videos"]>();
  let lastFinished: number | null = null;
  for (const message of messages) {
    for (const attachment of message.attachments) {
      if (isFinishedAd(message, attachment)) {
        const ad = attachmentAd(message, attachment);
        videos.set(ad, [...(videos.get(ad) ?? []), { attachment, message: message.seq }]);
        lastFinished = ad;
      }
    }
  }
  // An ad replanned since its newest video: that video's scene times no longer match.
  const lacksCutMap = (ad: number) =>
    revisionOf(scenePlan, ad) > 0 && !videos.get(ad)?.at(-1)?.attachment.scene_times?.length;
  const titles = ideaTitles(messages);
  const adLabel = (ad: number) => (work.multiAd ? `Ad ${ad}` : "Your ad");
  const adTitle = (ad: number) => titles.get(ad) ?? (work.multiAd ? null : titles.get(0)) ?? null;
  // Each ad's newest finished video, shown together in one box instead of where it landed.
  const latest = latestVersions(messages, dropped);
  const inBox = new Set(latest?.rows.map((row) => row.attachment));
  // Work in progress has scene cards before the first delivery.
  const asked = sceneAsk && !videos.has(sceneAsk.ad) ? [sceneAsk.ad] : [];
  const sceneAds = [...work.byAd.values()]
    .filter(({ cards }) => cards.length > 0)
    .map(({ ad }) => ad);
  const panelAds: PanelAd[] = [...new Set([...videos.keys(), ...asked, ...sceneAds])]
    .filter((ad) => !dropped.includes(ad))
    .sort((a, b) => a - b)
    .flatMap((ad) => {
      const adWork = work.byAd.get(ad);
      return adWork
        ? [
            {
              ad,
              label: adLabel(ad),
              clipAdLabel: work.multiAd ? adLabel(ad) : undefined,
              work: adWork,
              videos: videos.get(ad) ?? [],
              cut: !lacksCutMap(ad),
            },
          ]
        : [];
    });
  const shownAd =
    panelAds.find(({ ad }) => ad === chosenAd) ??
    panelAds.find(({ ad }) => ad === lastFinished) ??
    panelAds.at(-1);
  const adsShown = adsOpen && shownAd !== undefined;
  // Both open with room for one: the ads show, and the notes come back after them.
  const notesPanelShown = notesShown && notesOpen && !(onePanel && adsShown);
  // Told once the chat's messages are in, so going from chat to chat doesn't unfold the list
  // for the moment before the next chat's ads show.
  const rightPanel = adsShown || notesPanelShown;
  const tellRightPanel = useEffectEvent((open: boolean) => onRightPanel?.(open));
  useEffect(() => {
    if (sessionId === null || loaded) tellRightPanel(rightPanel);
  }, [sessionId, loaded, rightPanel]);
  const postQuestion = usePostQuestion({
    sessionId,
    asks: !staff && !someoneElses,
    videos: new Map(
      [...videos].map(([ad, made]) => [ad, made.map((one) => one.attachment.url)] as const),
    ),
    shown: adsShown && shownAd ? shownAd.ad : null,
  });
  const fixPointer = useFixPointer({
    sessionId,
    asks: !staff && !someoneElses,
    finished: [...videos.keys()],
  });
  const panelId = `results-panel-${sessionId ?? "new"}`;
  const notesPanelId = `notes-panel-${sessionId ?? "new"}`;
  /** A small picture of an ad: its first scene as it is in the ad. */
  const adPicture = (ad: number) => {
    const adWork = work.byAd.get(ad);
    const first = adWork?.cards[0];
    if (!adWork || !first) return null;
    return (
      adWork.versions.get(first.scene)?.find((one) => one.in_ad)?.picture ??
      first.picture?.url ??
      first.clips.at(-1)?.picture?.url ??
      null
    );
  };
  const attachmentView = (message: Message, attachment: Attachment, index: number) => {
    const ad = attachmentAd(message, attachment);
    const finished = isFinishedAd(message, attachment);
    if (inBox.has(attachment)) return null;
    const earlier = finished && attachment !== videos.get(ad)?.at(-1)?.attachment;
    const label = attachmentLabel(message, attachment, index, work.multiAd);
    return (
      <AttachmentView
        key={attachment.position}
        attachment={attachment}
        role={message.role}
        label={label}
        cover={covers.get(attachment)?.url}
        arriving={pictureActivity.landed.get(message.seq)}
        markFix={
          finished
            ? undefined
            : attachmentFix(
                message,
                attachment,
                label,
                openMarkFix,
                work.multiAd ? adLabel(ad) : undefined,
              )
        }
        finished={
          finished
            ? {
                label: adLabel(ad),
                title: adTitle(ad),
                picture: adPicture(ad),
                earlier,
                onOpen: () => {
                  openAds(ad);
                  if (earlier) setEarlierAsk({ ad, request: ++requests.current });
                },
              }
            : null
        }
      />
    );
  };
  const covers = new Map(
    cards.flatMap((card) => card.clips.map((clip) => [clip.file, clip.picture])),
  );

  const latestBox = latest && [
    <li key={`latest-versions-${latest.newest}`} className="message latest-versions-message">
      <LatestVersionsBox
        box={latest}
        row={({ ad }) => ({
          label: adLabel(ad),
          title: adTitle(ad),
          picture: adPicture(ad),
          onOpen: () => openAds(ad),
        })}
      />
    </li>,
    // The ideas left on the card, where the owner is once an ad is done.
    leftIdeas && (
      <li key={`other-ideas-${leftIdeas.card.id}`} className="message other-ideas-message">
        <OtherIdeas ideas={leftIdeas} asks={ideaAsks} limit={freeAds} />
      </li>
    ),
  ];
  // A message whose only video is in the box leaves no row; it is dropped after notices are
  // joined and grouped, so the notices on either side of it stay apart as before.
  const onlyBoxed = new Set(
    messages.filter((message) => onlyInBox(message, latest)).map(({ seq }) => seq),
  );
  const conversation = groupNotices(joinStarts(messages.filter(shown), work.multiAd)).filter(
    (entry) => Array.isArray(entry) || !onlyBoxed.has(entry.seq),
  );
  // The box sits right above the owner's first message after the newest video, else last.
  const boxAt = latest?.before
    ? conversation.findIndex((entry) => !Array.isArray(entry) && entry.seq === latest.before)
    : -1;

  const watchNotice = (message: Message, target: NonNullable<Message["watch"]>) =>
    openAds(messageAd(message), target.scene, target.clip);
  // Only the latest notice saying the free ad limit stopped an ad shows the stop box.
  const latestStop = messages.filter((message) => message.wants_more_ads).at(-1)?.seq;
  const noticeView = (message: Message) => (
    <NoticeRow
      message={message}
      attachmentView={attachmentView}
      onWatch={watchNotice}
      freeAds={message.seq === latestStop ? freeAds : null}
    />
  );

  const entryRow = (entry: (typeof conversation)[number]) => {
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
        <TriesView
          text={message.text}
          tries={message.tries}
          adLabel={work.multiAd ? adLabel(messageAd(message)) : undefined}
          onMarkFix={openMarkFix}
        />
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
        changeCard={changeCard}
        keepCardDraft={(card, draft) => cardDrafts.current.set(card, draft)}
        producerReadUpTo={producerReadUpTo}
        cardOnHold={cardOnHold && message.seq === openCard?.seq}
        handedOver={handOver.card !== null && message.plan_card?.id === handOver.card}
        onHandedOver={() => setHandOver((was) => ({ ...was, card: HANDED_OVER }))}
        pendingPastedPages={pendingPastedPages}
        taken={taken}
        onEdited={(edited) => {
          if (edited) show([edited], false);
          else show([], false, [message.seq]);
        }}
        onRefresh={() => pollNow.current()}
        freeAds={freeAds}
        ideasLeft={message.plan_card?.id === leftIdeas?.card.id ? leftIdeas : null}
        ideaAsks={ideaAsks}
        showTime={staff}
      />
    );
  };

  const chat = (
    <section className="chat" data-area="Chat">
      <header className="chat-top">
        {!sidebarOpen && (
          <button className="icon-button tap-area" onClick={onShowSidebar} aria-label="Show chats">
            <SidebarIcon />
          </button>
        )}
        {back && (
          <button
            type="button"
            className="chat-back tap-area"
            aria-label={`Back to ${back.to}`}
            onClick={back.onPress}
          >
            ←<span className="chat-back-to"> Back to {back.to}</span>
          </button>
        )}
        <span className="chat-title">
          {/* A chat named with only its shop's thread link goes by the shop's name. */}
          {(title === UNTITLED && shop.about && !shop.about.own ? shop.about.shop : title) ??
            (sessionId ? UNTITLED : "New chat")}
          {titleSite && <span className="chat-title-site"> · {titleSite}</span>}
        </span>
        {shop.chat && <ShopPill shop={shop.chat} onPick={shop.pick} />}
        {notesShown && (
          <FixStatusPill
            sessionId={sessionId}
            picked={fixStatuses}
            statuses={staffStatuses}
            onChange={(picked) => onFixStatusesChanged?.(sessionId, picked)}
            onSaved={shop.refresh}
            onStatusesChanged={(change) => onStaffStatusesChanged?.(change)}
          />
        )}
        {notesShown && (
          <NotesButton
            open={notesPanelShown}
            noted={note.text.trim() !== ""}
            panelId={notesPanelId}
            onToggle={() => showNotes(!notesPanelShown)}
          />
        )}
        {panelAds.length > 0 && (
          <button
            type="button"
            className="results-panel-pill tap-area"
            aria-expanded={adsShown}
            aria-controls={adsShown ? panelId : undefined}
            onClick={() => {
              if (adsOpen) adsClosed.current = true;
              else makeWayForAds();
              setPutAway((away) => ({ ...away, ads: false }));
              setAdsOpen(!adsOpen);
            }}
          >
            Your ads · {panelAds.length}
          </button>
        )}
      </header>
      <ShopEmailLine
        shop={shop.chat}
        about={shop.about}
        problem={shop.problem}
        onToSend={onToSend}
        onOpenChat={onOpenChat}
        onActivity={onActivity}
      />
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
                  <h1>
                    What are we <span className="hero-accent">making</span> today?
                  </h1>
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
                {conversation.flatMap((entry, at) => [
                  ...(at === boxAt && latestBox ? latestBox : []),
                  entryRow(entry),
                ])}
                {boxAt === -1 && latestBox}
              </ol>

              {pictureActivity.active.length + pictureActivity.departing.length > 0 && (
                <PictureProgressFrames
                  active={pictureActivity.active}
                  departing={pictureActivity.departing}
                  onDeparted={(key) =>
                    setPictureActivity((current) => ({
                      ...current,
                      departing: current.departing.filter((picture) => picture.key !== key),
                    }))
                  }
                />
              )}

              {waitingOnOwner && (
                <div className="working-waiting" aria-live="polite">
                  Waiting for your answer
                  {cardOutOfSight && (
                    <button
                      type="button"
                      className="working-waiting-link tap-area"
                      onClick={() =>
                        thread.current
                          ?.querySelector(`[data-plan-card="${openCard.plan_card!.id}"]`)
                          ?.scrollIntoView({ behavior: "smooth", block: "start" })
                      }
                    >
                      See the ideas
                    </button>
                  )}
                </div>
              )}
              {agentWorking &&
                (adsWait !== null ? (
                  <WaitBox
                    wait={adsWait}
                    otherwise={<Working cards={cards} since={turnStarted} stepLine={stepLine} />}
                  />
                ) : writingCard !== null ? (
                  <PlanCardWriting card={writingCard} since={turnStarted} />
                ) : waitShown !== null ? (
                  <IdeasWaitSteps wait={waitShown} since={turnStarted} />
                ) : (
                  <Working cards={cards} since={turnStarted} stepLine={stepLine} wait={ownerWait} />
                ))}
            </div>
          </div>

          <div className="composer-wrap">
            {scrolledUp && (
              <button
                type="button"
                className="to-bottom tap-area"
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
            {cardSavedLine && (
              <p className="card-saved-line" role="status">
                {cardSavedLine}
              </p>
            )}
            {askPassword && onSetPassword && (
              <div className="password-ask" role="group" aria-label="Set a password">
                <p>Set a password so you can sign in from anywhere</p>
                <button type="button" className="password-ask-set tap-area" onClick={onSetPassword}>
                  Set password
                </button>
                <button
                  type="button"
                  className="text-button tap-area"
                  onClick={() => setAskPassword(false)}
                >
                  Not now
                </button>
              </div>
            )}
            {/* An open Ideas card shows its own stop box, unless it is folded on hold. */}
            {freeAds?.paused && (!openCard || cardOnHold) && (
              <div className="paused-stop">
                <LimitStop limit={freeAds} />
              </div>
            )}
            <Composer
              thread={thread}
              text={draft}
              onChange={setDraft}
              onSend={sendFromBox}
              notes={work.noteList}
              onPause={
                pausable
                  ? async () => {
                      // Shown at once: the press cuts the turn whatever the request's timing.
                      setPaused(true);
                      await pauseSession(sessionId as string);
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
        {adsShown && (
          <AdsPanel
            id={panelId}
            sessionId={sessionId}
            ads={panelAds}
            shown={shownAd}
            onChoose={setChosenAd}
            onClose={() => {
              adsClosed.current = true;
              setPutAway((away) => ({ ...away, ads: false }));
              setAdsOpen(false);
            }}
            ask={sceneAsk}
            earlier={earlierAsk}
            onMarkFix={openMarkFix}
            postQuestion={postQuestion}
            fixPointer={fixPointer}
            devNote={devNote}
            jump={panelJump}
          />
        )}
        {notesPanelShown && (
          <NotesPanel id={notesPanelId} note={note} onClose={() => showNotes(false)} />
        )}
      </div>
    </section>
  );
  return (
    <AskForMoreAds.Provider value={sessionId && !someoneElses ? askMoreAds : null}>
      <OpenOfferPage.Provider value={sessionId && !someoneElses ? openOfferPage : null}>
        <OpenOtherProduct.Provider value={sessionId && onNewChat ? goToOther : null}>
          <RepliesProvider messages={messages}>
            {chat}
            {markFix && (
              <MarkFixPanel
                source={markFix.source}
                trigger={markFix.trigger}
                onClose={() => setMarkFix(null)}
                onSend={(fixes, photos, photoFixes) => send("", photos, { fixes, photoFixes })}
              />
            )}
          </RepliesProvider>
        </OpenOtherProduct.Provider>
      </OpenOfferPage.Provider>
    </AskForMoreAds.Provider>
  );
}

function ideaTitle(card: PlanCard, index: number): string {
  return card.questions.find((question) => question.key === "plan")?.choices[index]?.title ?? "";
}

/** How each plan card stands, by its id, from the whole chat rather than from when its
 * message was read: answered once the owner's answer to it is in the chat, replaced once a
 * newer card is, closed when an older chat's app closed it while ads were being made (the
 * app no longer closes cards), open otherwise. */
export function planCardStates(messages: Message[]): Map<number, CardState> {
  const answered = new Set(messages.map((message) => message.answers_plan_card).filter(Boolean));
  const cards = messages.flatMap((message) => (message.plan_card ? [message.plan_card] : []));
  return new Map(
    cards.map((card, index) => [
      card.id,
      answered.has(card.id) || card.state === "answered"
        ? "answered"
        : index < cards.length - 1
          ? "replaced"
          : card.state === "replaced"
            ? "closed"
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

function sameLimit(a: FreeAdsLimit | null, b: FreeAdsLimit | null) {
  return JSON.stringify(a) === JSON.stringify(b);
}

function sameNumbers(a: readonly number[], b: readonly number[]) {
  return a.length === b.length && a.every((number, i) => number === b[i]);
}

/** Where `child` sits in the scrolling `el`, from the top of everything it holds. */
function placeIn(el: HTMLElement, child: Element): number {
  return el.scrollTop + child.getBoundingClientRect().top - el.getBoundingClientRect().top;
}
