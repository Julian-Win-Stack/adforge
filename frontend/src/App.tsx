import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type Dispatch,
  type SetStateAction,
} from "react";
import { sendWaiting, showChat, startDoorRecording, startRecording } from "./pageSeen";
import { keepScreen } from "./screenKeeper";
import { RecordingPage, recordingInPath } from "./RecordingPage";
import { ConfirmPage, InviteDialog, InvitePage, ResetPage, SignInPage } from "./Account";
import { Chat } from "./Chat";
import { DownloadLock } from "./downloadLock";
import { NewVersionBar } from "./NewVersionBar";
import { takeChatLeft, useOpenChat } from "./newVersion";
import { OfferPage } from "./OfferPage";
import { PeopleDialog } from "./People";
import { ActivityDialog, activityInPath, type ActivityLink } from "./Activity";
import { NARROW, TIGHT, useScreenIs } from "./screenRoom";
import { RemoveMyCardWindow } from "./RemoveMyCard";
import { SessionList } from "./SessionList";
import { sessionTitle, sessionTitleParts } from "./sessionTitle";
import { linksToShop } from "./shopPage";
import { TermsPage, termsInPath } from "./TermsPage";
import { PayPage, payInPath } from "./PayPage";
import { PricingWindow, UsageMeter } from "./UsageMeter";
import { SetPasswordDialog } from "./SetPassword";
import { StartPage } from "./StartPage";
import { WatchPage, watchCode } from "./WatchPage";
import { ConnectionsDialog, connectionsInPath } from "./Connections";
import { ShopWritingDialog, writingInPath, type AddedRule } from "./ShopWriting";
import { ToSendDialog, toSendInPath, type ToSendKept } from "./ToSend";
import { DevNotePage, DevNotesList, devNotesInPath, adInQuery, type ChatAd } from "./DevNotes";
import {
  listFolders,
  listSessions,
  listStaffStatuses,
  emailedVideo,
  me,
  onSignedOut,
  signOut,
  startCardPage,
  startPayPage,
  type Account,
  type Folder,
  type FreeAdsLimit,
  type Sent,
  type Session,
  type ShopOffer,
  type StaffStatus,
} from "./api";
import { pickShop, type OwedPage } from "./outreachApi";
import { useOutreachSummary } from "./outreachSummary";
import { NO_STATUSES, type StatusesChange } from "./StaffNotes";
import { goTo } from "./goTo";
import { keepSavedVideosFor } from "./savedVideos";

const SIDEBAR_MIN = 200;
const SIDEBAR_MAX = 480;
const SIDEBAR_STEP = 16;

/** A page opened from a link: an invite (`/invite/<token>`), a shop's own link
 * (`/start/<token>`, ticket #2016), a confirm link we emailed
 * (`/confirm/<token>`) or a reset link we emailed (`/reset/<uid>/<token>`); null on any
 * other page. */
type LinkPage =
  | { kind: "invite"; token: string }
  | { kind: "start"; token: string }
  | { kind: "confirm"; token: string }
  | { kind: "reset"; uid: string; token: string };

function decoded(part: string): string {
  try {
    return decodeURIComponent(part);
  } catch {
    // A mangled link: the server answers that it isn't one, and the page says so.
    return part;
  }
}

function linkPage(): LinkPage | null {
  const path = window.location.pathname;
  const invite = path.match(/^\/invite\/([^/]+)\/?$/);
  if (invite) return { kind: "invite", token: decoded(invite[1]) };
  const start = path.match(/^\/start\/([^/]+)\/?$/);
  if (start) return { kind: "start", token: decoded(start[1]) };
  const confirm = path.match(/^\/confirm\/([^/]+)\/?$/);
  if (confirm) return { kind: "confirm", token: decoded(confirm[1]) };
  const reset = path.match(/^\/reset\/([^/]+)\/([^/]+)\/?$/);
  if (reset) return { kind: "reset", uid: decoded(reset[1]), token: decoded(reset[2]) };
  return null;
}

/** The chat a `/chats/<id>` link opens, as staff's ask-for-more-ads email gives it. */
function chatInPath(): string | null {
  const chat = window.location.pathname.match(/^\/chats\/([^/]+)\/?$/);
  return chat ? decoded(chat[1]) : null;
}

/** Where Stripe's card or pay page sent the shop back to: a chat, `/chats/<id>?card=saved`
 * or `?card=paid` (spec #1544), or the start page, `/?card=saved` (ticket #1585, chat
 * null); null when the page wasn't opened from Stripe. */
type BackFromCard = { chat: string | null };

function backFromCardPage(): BackFromCard | null {
  const back = new URLSearchParams(window.location.search).get("card");
  if (back !== "saved" && back !== "paid") return null;
  if (/^\/?$/.test(window.location.pathname)) return { chat: null };
  const chat = chatInPath();
  return chat === null ? null : { chat };
}

/** Whether the page was opened from a `/people` link: staff's People list opens at once. */
function peopleInPath(): boolean {
  return /^\/people\/?$/.test(window.location.pathname);
}

/** Whether the page was opened at `/offer`: staff's Offer page opens at once. */
function offerInPath(): boolean {
  return /^\/offer\/?$/.test(window.location.pathname);
}

/** A shared video's page for anyone holding its link (spec #1330), the public Terms (spec
 * #1544), the public pay link (ticket #1989), or the app. */
export function App() {
  const [watch] = useState(watchCode);
  const [terms] = useState(termsInPath);
  const [pay] = useState(payInPath);
  const page = terms ? (
    <TermsPage />
  ) : pay ? (
    <PayPage />
  ) : watch === null ? (
    <AccountApp />
  ) : (
    <WatchPage code={watch} />
  );
  // The dev server rebuilds as it goes: only a deployed build checks for a newer one.
  return (
    <>
      {page}
      {import.meta.env.PROD && <NewVersionBar />}
    </>
  );
}

/** Asks who is signed in, then shows the sign-in page, an invite page or the app. A 401 from
 * any call brings the sign-in page back over the app, which stays as it was underneath:
 * signing in again as the same person shows it again, typed words and open chat included. */
function AccountApp() {
  // undefined while asking the server, null when nobody is signed in.
  const [account, setAccount] = useState<Account | null | undefined>(undefined);
  // Whose app is kept: the last person signed in, until they sign out themselves.
  const [kept, setKept] = useState<Account | null>(null);
  const [opened, setOpened] = useState(linkPage);
  const [openId, setOpenId] = useState<string | null>(chatInPath);
  const [backFromCard, setBackFromCard] = useState(backFromCardPage);
  // The code of the video an older "ad is ready" email's chat address opens, signed out.
  const [emailed, setEmailed] = useState<string | null>(null);
  const [peopleLink] = useState(peopleInPath);
  const [offerLink] = useState(offerInPath);
  const [activityLink] = useState(activityInPath);
  const [recordingLink] = useState(recordingInPath);
  const [connectionsLink] = useState(connectionsInPath);
  const [writingLink] = useState(writingInPath);
  const [toSendLink] = useState(toSendInPath);
  const [devNotesLink] = useState(devNotesInPath);
  // A dev note's Go to chat link: `/chats/<id>?ad=N&version=V` (spec #1974).
  const [adLink] = useState(() => {
    const chat = chatInPath();
    const onScreen = chat === null ? null : adInQuery();
    return chat !== null && onScreen !== null ? { chat, onScreen } : null;
  });
  const [error, setError] = useState<string | null>(null);
  useOpenChat(openId, kept?.email);

  // The chat open again after the app updated itself (issue #2077).
  const [reopened, setReopened] = useState<string | null>(null);

  function reopenChat(who: Account) {
    const left = takeChatLeft(who.email);
    if (left === null) return;
    setReopened(left);
    // A link to a chat still opens that chat.
    setOpenId((current) => current ?? left);
  }

  useEffect(() => {
    let stale = false;
    me()
      .then(async (found) => {
        const chat = found === null && window.location.search === "" ? chatInPath() : null;
        // Not on the way back from Stripe or a dev note, which have a query. Any trouble here
        // leaves the sign-in page.
        const code = chat === null ? null : await emailedVideo(chat).catch(() => null);
        if (stale) return;
        setEmailed(code);
        setAccount((now) => (now === undefined ? found : now));
        setKept((now) => now ?? found);
        if (found) {
          reopenChat(found);
          void keepSavedVideosFor(found.email);
        }
      })
      .catch(() => {
        if (stale) return;
        setAccount((now) => (now === undefined ? null : now));
        setError("Couldn't reach the server. Reload the page to try again.");
      });
    const stop = onSignedOut(() => setAccount(null));
    return () => {
      stale = true;
      stop();
    };
  }, []);

  // The page records what a shop does (spec #1766), never what staff do, and not on a link's
  // page: its address holds the link's secret, and a screen recording keeps addresses.
  const records = opened === null && account?.records_activity === true && !account.is_staff;
  useEffect(() => {
    showChat(openId);
  }, [openId]);
  const recorded = records ? account.email : undefined;
  useEffect(() => (recorded === undefined ? undefined : startRecording(recorded)), [recorded]);
  // And what a shop does before it signs in: never what staff do, nor a shared video's page,
  // which has its own recording.
  const door =
    account !== undefined &&
    !records &&
    !kept?.is_staff &&
    (account === null ? opened !== null || emailed === null : account.records_activity === true);
  const doorLink = opened?.kind === "start" ? opened.token : undefined;
  useEffect(() => (door ? startDoorRecording(doorLink) : undefined), [door, doorLink]);
  // The shop's screen too, under the same page load, so after startRecording.
  const keepsScreen = records && account.records_screen === true;
  useEffect(() => (keepsScreen ? keepScreen() : undefined), [keepsScreen]);

  // A link from an email has done its work once the app shows: the address goes back to /.
  useEffect(() => {
    if (
      account &&
      (chatInPath() !== null ||
        peopleInPath() ||
        offerInPath() ||
        activityInPath() !== null ||
        connectionsInPath() ||
        writingInPath() ||
        toSendInPath() ||
        devNotesInPath() !== null ||
        backFromCardPage() !== null)
    ) {
      window.history.replaceState(null, "", "/");
    }
  }, [account]);

  function signedIn(who: Account) {
    setError(null);
    setOpened(null);
    if (window.location.pathname !== "/") window.history.replaceState(null, "", "/");
    // Someone else signing in gets a fresh app, not the last person's open chat.
    if (kept !== null && kept.email !== who.email) setOpenId(null);
    reopenChat(who);
    // Nor the last person's watched videos (spec #1754).
    void keepSavedVideosFor(who.email);
    setKept(who);
    setAccount(who);
  }

  async function leave() {
    try {
      sendWaiting();
      await signOut();
    } catch {
      setError("Couldn't sign out. Try again.");
      return;
    }
    setError(null);
    setOpenId(null);
    setKept(null);
    setAccount(null);
  }

  if (opened?.kind === "invite") return <InvitePage token={opened.token} onSignedIn={signedIn} />;
  // Not before the server has answered who is signed in: that answer also sets the CSRF
  // cookie, and one arriving mid-way through these pages' first POST would spoil its token.
  if (account === undefined) return null;
  if (account === null && emailed !== null) return <WatchPage code={emailed} />;
  if (opened?.kind === "start") {
    return (
      <StartPage
        token={opened.token}
        onSignedIn={(who, sessionId) => {
          signedIn(who);
          setOpenId(sessionId);
        }}
      />
    );
  }
  if (opened?.kind === "confirm") {
    return <ConfirmPage token={opened.token} onSignedIn={signedIn} />;
  }
  if (opened?.kind === "reset") {
    return <ResetPage uid={opened.uid} token={opened.token} onSignedIn={signedIn} />;
  }
  if (recordingLink !== null && account?.is_staff) return <RecordingPage link={recordingLink} />;
  // The app shown, or kept hidden under the sign-in page after the session ended.
  const workspace = account ?? kept;
  return (
    <>
      {account === null && (
        <>
          {error && (
            <p role="status" className="notice info app-error">
              {error}
            </p>
          )}
          <SignInPage onSignedIn={signedIn} />
        </>
      )}
      {workspace && (
        <div className="workspace" hidden={account === null}>
          <Workspace
            key={workspace.email}
            account={workspace}
            openId={openId}
            setOpenId={setOpenId}
            reopened={reopened}
            peopleLink={peopleLink}
            offerLink={offerLink}
            activityLink={activityLink}
            connectionsLink={connectionsLink}
            writingLink={writingLink}
            toSendLink={toSendLink}
            devNotesLink={devNotesLink}
            adLink={adLink}
            backFromCard={backFromCard}
            onCardChecked={() => setBackFromCard(null)}
            onPasswordSet={signedIn}
            onSignOut={() => void leave()}
            signOutError={error}
          />
        </div>
      )}
    </>
  );
}

/** The app itself, for a signed-in person: their chats on the side and the open chat. */
function Workspace({
  account,
  openId,
  setOpenId,
  reopened = null,
  peopleLink = false,
  offerLink = false,
  activityLink = null,
  connectionsLink = false,
  writingLink = false,
  toSendLink = false,
  devNotesLink = null,
  adLink = null,
  backFromCard = null,
  onCardChecked,
  onPasswordSet,
  onSignOut,
  signOutError,
}: {
  account: Account;
  /** Kept above the app, so the chat open when the session ended opens again after sign-in. */
  openId: string | null;
  setOpenId: Dispatch<SetStateAction<string | null>>;
  /** The chat opened again after an update, closed if it is no longer in the list. */
  reopened?: string | null;
  /** The page was opened from a link to People: staff see it at once. */
  peopleLink?: boolean;
  /** The page was opened at `/offer`: staff see the Offer page at once. */
  offerLink?: boolean;
  /** The page was opened at `/activity` or `/activity/<user id>`: staff see Activity at once. */
  activityLink?: ActivityLink | null;
  /** The page was opened at `/connections`: staff see Connections at once. */
  connectionsLink?: boolean;
  /** The page was opened at `/writing`: staff see "How I write to shops" at once. */
  writingLink?: boolean;
  /** The page was opened at `/to-send`: staff see To send at once. */
  toSendLink?: boolean;
  /** The page was opened at `/dev-notes` or `/dev-notes/<id>`: staff see it at once. */
  devNotesLink?: { note: string | null } | null;
  /** The page was opened at a chat's ad from a dev note: staff see that ad. */
  adLink?: ChatAd | null;
  /** Where Stripe's card page sent the shop back to, which checks for the card. */
  backFromCard?: BackFromCard | null;
  /** The check on the way back from Stripe has answered: its line shows only that once. */
  onCardChecked?: () => void;
  /** A shop's own link's account now has a password (ticket #2026). */
  onPasswordSet: (account: Account) => void;
  onSignOut: () => void;
  signOutError: string | null;
}) {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [staffStatuses, setStaffStatuses] = useState<StaffStatus[]>([]);
  const [folders, setFolders] = useState<Folder[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [inviting, setInviting] = useState(false);
  const [seeingPeople, setSeeingPeople] = useState(() => peopleLink && account.is_staff);
  const [seeingOffer, setSeeingOffer] = useState(() => offerLink && account.is_staff);
  const [seeingConnections, setSeeingConnections] = useState(account.is_staff && connectionsLink);
  const [seeingWriting, setSeeingWriting] = useState(account.is_staff && writingLink);
  /** A note about one shop on its way to the rules for every shop. */
  const [addedRule, setAddedRule] = useState<AddedRule | null>(null);
  const [seeingToSend, setSeeingToSend] = useState(account.is_staff && toSendLink);
  const [toSendKept, setToSendKept] = useState<ToSendKept | null>(null);
  const [seeingActivity, setSeeingActivity] = useState<ActivityLink | null>(() =>
    account.is_staff ? activityLink : null,
  );
  // The staff page the open chat was opened from, for its way back.
  const [cameFrom, setCameFrom] = useState<CameFrom | null>(null);
  // The words a new chat starts with in its message box; each Start its ad is a new request.
  const [startWith, setStartWith] = useState<{
    words: string;
    page: OwedPage;
    thread: number;
    request: number;
  } | null>(null);
  /** Why To send may still offer to start an ad that was started. Goes with the chat. */
  const [startNote, setStartNote] = useState<string | null>(null);
  /** What is typed in the open new chat, not sent. */
  const newChatWords = useRef("");
  const outreach = useOutreachSummary(account.is_staff);
  // Staff's dev notes (spec #1974): the list (note null) or one note's page, and whether the
  // page was opened from the list.
  const [seeingDevNotes, setSeeingDevNotes] = useState<{
    note: string | null;
    fromList: boolean;
  } | null>(() =>
    account.is_staff && devNotesLink ? { note: devNotesLink.note, fromList: false } : null,
  );
  // The ad a dev note's link opens in its chat; each Go to chat is a new request.
  const [chatAd, setChatAd] = useState<(ChatAd & { request: number }) | null>(() =>
    account.is_staff && adLink ? { ...adLink, request: 0 } : null,
  );
  // The account's free ad limit for the meter (ticket #1585): first as the server said who
  // is signed in, then as the open chat of their own or the card check last heard it.
  const [limit, setLimit] = useState<FreeAdsLimit | null>(account.ad_limit ?? null);
  // The Pricing window, and what opened it: See pricing, or a press on a locked Download.
  const [seeingPricing, setSeeingPricing] = useState<false | "meter" | "download">(false);
  // While the account may not download (spec #2083): what a press on Download does instead.
  const openDownloadOffer = useCallback(() => setSeeingPricing("download"), []);
  const downloadLock = limit?.download_open === false ? openDownloadOffer : null;
  const [removingCard, setRemovingCard] = useState(false);
  const [settingPassword, setSettingPassword] = useState(false);
  const setPassword = account.set_password ? () => setSettingPassword(true) : undefined;
  // Signing in again as the same person keeps this app, so their count is read again.
  const [limitFrom, setLimitFrom] = useState(account);
  if (limitFrom !== account) {
    setLimitFrom(account);
    setLimit(account.ad_limit ?? null);
  }
  // The copy just made with Duplicate, and the name of the session it was copied from.
  const [copied, setCopied] = useState<{ id: string; from: string } | null>(null);
  const [copiedAfter, setCopiedAfter] = useState<Record<string, string>>({});
  // Where the chat list has no room beside the chat (a phone, or zoomed in with a right panel
  // open), it folds away and opens over the chat. `listDocked` keeps what the owner chose for
  // the roomy layout, so zooming back out brings the list back.
  const [rightPanelOpen, setRightPanelOpen] = useState(false);
  const narrow = useScreenIs(NARROW);
  const tight = useScreenIs(TIGHT);
  const listFloats = narrow || (tight && rightPanelOpen);
  const [listDocked, setListDocked] = useState(true);
  const [listOver, setListOver] = useState(false);
  if (listOver && !listFloats) setListOver(false);
  const sidebarOpen = listFloats ? listOver : listDocked;
  const setSidebarOpen = listFloats ? setListOver : setListDocked;
  const [sidebarWidth, setSidebarWidth] = useState(272);
  const [sidebarDrag, setSidebarDrag] = useState<{
    pointerId: number;
    startX: number;
    startWidth: number;
  } | null>(null);

  function resizeSidebar(width: number) {
    setSidebarWidth(Math.min(SIDEBAR_MAX, Math.max(SIDEBAR_MIN, width)));
  }

  useEffect(() => {
    listSessions()
      .then((found) => {
        setSessions(found);
        // Gone, or no longer theirs, since the update: the app opens as usual.
        if (!found.some((one) => one.id === reopened))
          setOpenId((current) => (current === reopened ? null : current));
      })
      .catch(() => setError("Couldn't load your chats."));
    listFolders()
      .then(setFolders)
      .catch(() => setError("Couldn't load your folders."));
  }, [reopened, setOpenId]);

  // Staff's statuses for the chips and the top bar's pill (#1749).
  const staff = account.is_staff;
  useEffect(() => {
    if (!staff) return;
    listStaffStatuses()
      .then(setStaffStatuses)
      .catch(() => setError("Couldn't load the statuses."));
  }, [staff]);

  /** The statuses after an edit: a removed one leaves the chats that had it. */
  function statusesChanged({ update, removed }: StatusesChange) {
    setStaffStatuses(update);
    if (removed === undefined) return;
    setFolders((all) =>
      all.map((one) =>
        one.staff_statuses?.includes(removed)
          ? { ...one, staff_statuses: one.staff_statuses.filter((id) => id !== removed) }
          : one,
      ),
    );
    setSessions((all) =>
      all.map((one) =>
        one.staff_statuses?.includes(removed)
          ? { ...one, staff_statuses: one.staff_statuses.filter((id) => id !== removed) }
          : one,
      ),
    );
  }

  /** Keeps the sidebar in step: a renamed session stays where it is, a new one goes on top.
   * Only the chat list carries staff's status and copyable ads, so a row keeps them when
   * an answer that doesn't carry them replaces the row. */
  function remember(session: Session) {
    setSessions((all) =>
      all.some((one) => one.id === session.id)
        ? all.map((one) =>
            one.id !== session.id
              ? one
              : {
                  ...session,
                  staff_statuses:
                    "staff_statuses" in session ? session.staff_statuses : one.staff_statuses,
                  copyable_ads: "copyable_ads" in session ? session.copyable_ads : one.copyable_ads,
                },
          )
        : [session, ...all],
    );
  }

  /** After a Send the server marks the shop's chats "Already sent". Nothing shows when the
   * list can't be had: the next load brings it. */
  function refreshStatuses() {
    outreach.refresh();
    listSessions()
      .then((found) => {
        const statuses = new Map(found.map((one) => [one.id, one.staff_statuses]));
        setSessions((all) =>
          all.map((one) =>
            statuses.has(one.id) ? { ...one, staff_statuses: statuses.get(one.id) } : one,
          ),
        );
      })
      .catch(() => {});
  }

  /** A folder made goes in the list; a renamed one keeps its place. */
  function rememberFolder(folder: Folder) {
    setFolders((all) =>
      all.some((one) => one.id === folder.id)
        ? all.map((one) => (one.id === folder.id ? folder : one))
        : [...all, folder],
    );
  }

  function forgetSessions(ids: Set<string>) {
    setSessions((all) => all.filter((one) => !ids.has(one.id)));
    setOpenId((current) => (current !== null && ids.has(current) ? null : current));
    if (openId !== null && ids.has(openId)) setCameFrom(null);
    if (openId !== null && ids.has(openId)) setListOver(false);
  }

  async function forgetFolder(folderId: string, withSessions: boolean) {
    if (withSessions) {
      try {
        const visible = await listSessions();
        const ids = new Set(visible.map((one) => one.id));
        setSessions(visible);
        setOpenId((current) => (current !== null && !ids.has(current) ? null : current));
        if (openId !== null && !ids.has(openId)) setCameFrom(null);
        if (openId !== null && !ids.has(openId)) setListOver(false);
      } catch {
        setError("The folder was deleted, but your chats couldn't be refreshed.");
      }
    } else {
      // What was inside moves up to where the folder was.
      const parent = folders.find((one) => one.id === folderId)?.parent ?? null;
      setSessions((all) =>
        all.map((one) => (one.folder === folderId ? { ...one, folder: parent } : one)),
      );
    }
    setFolders((all) => all.filter((one) => one.id !== folderId));
    // Folders inside it moved up (renamed when a name was taken there) or went with it.
    try {
      setFolders(await listFolders());
    } catch {
      setError("The folder was removed, but your folders couldn't be refreshed.");
    }
  }

  const open = sessions.find((one) => one.id === openId) ?? null;
  // The open chat when it is the signed-in person's own: Stripe comes back to it.
  const ownOpenId = open?.owner_email ? null : openId;

  /** The Pricing window's button: Stripe's card page, or its pay page after launch or a
   * failed charge. It comes back to the open chat, or to the start page. */
  async function openOfferPage(kind: ShopOffer["kind"]) {
    const start = kind === "card" ? startCardPage : startPayPage;
    goTo(await start(ownOpenId));
  }
  const heading = open ? sessionTitleParts(open, { staff }) : null;
  const openWaiting = open?.waiting === true;

  // Ads of the open chat that finished while the tab was hidden; coming back clears them.
  const [ready, setReady] = useState<{ session: string; ads: number[] } | null>(null);
  const readyAds = ready !== null && ready.session === openId ? ready.ads.length : 0;

  useEffect(() => {
    const back = () => {
      if (document.visibilityState === "visible") setReady(null);
    };
    document.addEventListener("visibilitychange", back);
    return () => document.removeEventListener("visibilitychange", back);
  }, []);

  useEffect(() => {
    document.title =
      readyAds > 1
        ? ADS_READY_TITLE
        : readyAds === 1
          ? AD_READY_TITLE
          : openWaiting
            ? WAITING_TITLE
            : APP_TITLE;
  }, [openWaiting, readyAds]);

  /** A list lying over the chat is put away once a session is picked. */
  function go(sessionId: string | null) {
    setChatAd(null);
    setCameFrom(null);
    setStartNote(null);
    // New chat, pressed while on a new chat, keeps what is typed there.
    if (sessionId !== null || openId !== null) setStartWith(null);
    setOpenId(sessionId);
    setListOver(false);
  }

  /** A staff page opens a chat, whose top bar then has the way back to that page. */
  function goFrom(from: CameFrom, sessionId: string) {
    go(sessionId);
    setCameFrom(from);
  }

  function goBack(from: CameFrom) {
    setCameFrom(null);
    if (from.page === "to-send") setSeeingToSend(true);
    else setSeeingActivity(from.at);
  }

  /** To send's Start its ad: a new chat with the product page typed in, for staff to send. */
  function startAd(page: OwedPage, thread: number) {
    const typed = openId === null ? newChatWords.current.trim() : "";
    const lose = "The new chat has words you haven't sent. Replace them with this product page?";
    if (typed !== "" && typed !== startWith?.words && !window.confirm(lose)) return;
    go(null);
    setStartWith((before) => ({
      words: page.url,
      page,
      thread,
      request: (before?.request ?? 0) + 1,
    }));
  }

  /** The shop's row on To send then leads to the chat just begun, so nobody pays for a second
   * ad. Staff are told when it doesn't. */
  async function tellToSend(sent: Sent, begun: { page: OwedPage; thread: number }) {
    const pick = () => pickShop(sent.session.id, begun.thread);
    if (!linksToShop(sent.message.text, begun.page)) {
      setStartNote(
        "This chat isn't on that shop's page, so To send still offers Start its ad for the shop.",
      );
      return;
    }
    try {
      await pick().catch(pick);
    } catch {
      setStartNote(
        "This shop's ad is started, but To send couldn't save that. Don't press Start its ad again.",
      );
    }
  }

  /** A dev note's Go to chat: the chat opens at the ad and version last typed on. */
  function goToAd(to: ChatAd) {
    setSeeingDevNotes(null);
    setCameFrom(null);
    setChatAd((before) => ({ ...to, request: (before?.request ?? 0) + 1 }));
    setOpenId(to.chat);
    setListOver(false);
  }
  const typedIn = openId === null ? startWith : null;
  const adHere = chatAd !== null && chatAd.chat === openId ? chatAd : null;

  /** The session list's copy opens the new session below its source, named after it. */
  function openCopy(original: Session, copy: Session) {
    setSessions((all) => all.flatMap((one) => (one.id === original.id ? [one, copy] : [one])));
    setCopiedAfter((all) => ({ ...all, [copy.id]: original.id }));
    setCopied({ id: copy.id, from: sessionTitle(original, { staff }) });
    go(copy.id);
  }

  return (
    <div
      className={`app ${sidebarOpen ? "sidebar-open" : "sidebar-closed"}${listFloats ? " sidebar-floats" : ""}`}
      data-resizing={sidebarDrag !== null || undefined}
      style={
        {
          // A list dragged wide still leaves 420px for the chat beside a 340px right panel.
          "--session-sidebar-width": rightPanelOpen
            ? `min(${sidebarWidth}px, 100vw - 760px)`
            : `${sidebarWidth}px`,
        } as CSSProperties
      }
    >
      {(error ?? signOutError ?? startNote) && (
        <p role="alert" className="notice info app-error">
          {error ?? signOutError ?? startNote}
        </p>
      )}
      {inviting && <InviteDialog onClose={() => setInviting(false)} />}
      {seeingPeople && (
        <PeopleDialog
          onClose={() => setSeeingPeople(false)}
          onActivity={(person) => {
            setSeeingPeople(false);
            setSeeingActivity({ person });
          }}
        />
      )}
      {seeingOffer && <OfferPage onClose={() => setSeeingOffer(false)} />}
      {seeingActivity && (
        <ActivityDialog
          start={seeingActivity}
          onClose={() => setSeeingActivity(null)}
          onOpenChat={(id, at) => goFrom({ page: "activity", at }, id)}
          onToSend={() => setSeeingToSend(true)}
        />
      )}
      {seeingConnections && (
        <ConnectionsDialog
          onClose={() => {
            setSeeingConnections(false);
            outreach.refresh();
          }}
        />
      )}
      {seeingToSend && (
        <ToSendDialog
          notRead={outreach.summary?.not_read}
          kept={toSendKept}
          onClose={(kept) => {
            setToSendKept(kept);
            setSeeingToSend(false);
            outreach.refresh();
          }}
          onConnections={() => setSeeingConnections(true)}
          onOpenChat={(id) => goFrom({ page: "to-send" }, id)}
          onSent={refreshStatuses}
          onStartAd={startAd}
          onUseForEvery={(kind, text) => {
            setAddedRule({ kind, text });
            setSeeingWriting(true);
          }}
        />
      )}
      {seeingWriting && (
        <ShopWritingDialog
          add={addedRule}
          onClose={() => {
            setSeeingWriting(false);
            setAddedRule(null);
          }}
        />
      )}
      {seeingDevNotes &&
        (seeingDevNotes.note === null ? (
          <DevNotesList
            onClose={() => setSeeingDevNotes(null)}
            onOpen={(note) => setSeeingDevNotes({ note, fromList: true })}
          />
        ) : (
          <DevNotePage
            id={seeingDevNotes.note}
            onClose={() => setSeeingDevNotes(null)}
            onGoToChat={goToAd}
            onBack={
              seeingDevNotes.fromList
                ? () => setSeeingDevNotes({ note: null, fromList: false })
                : undefined
            }
          />
        ))}
      {seeingPricing && limit && (
        <PricingWindow
          limit={limit}
          onPress={openOfferPage}
          onClose={() => setSeeingPricing(false)}
          seenAs={seeingPricing}
        />
      )}
      {removingCard && (
        <RemoveMyCardWindow
          onRemoved={(left) => {
            setRemovingCard(false);
            setLimit(left);
          }}
          onClose={() => setRemovingCard(false)}
        />
      )}
      {settingPassword && (
        <SetPasswordDialog
          account={account}
          onSet={onPasswordSet}
          onClose={() => setSettingPassword(false)}
        />
      )}
      <SessionList
        account={account}
        onSetPassword={setPassword}
        onRemoveCard={
          limit?.month?.kind === "free_until_launch" ? () => setRemovingCard(true) : undefined
        }
        onSignOut={onSignOut}
        onInvite={account.is_staff ? () => setInviting(true) : undefined}
        onPeople={account.is_staff ? () => setSeeingPeople(true) : undefined}
        onActivity={account.is_staff ? () => setSeeingActivity({ person: null }) : undefined}
        onToSend={account.is_staff ? () => setSeeingToSend(true) : undefined}
        onConnections={account.is_staff ? () => setSeeingConnections(true) : undefined}
        onWriting={account.is_staff ? () => setSeeingWriting(true) : undefined}
        onOffer={account.is_staff ? () => setSeeingOffer(true) : undefined}
        onDevNotes={
          account.is_staff ? () => setSeeingDevNotes({ note: null, fromList: false }) : undefined
        }
        toSendCount={outreach.summary?.to_send ?? null}
        notRead={outreach.summary?.not_read.length}
        meter={limit && <UsageMeter limit={limit} onPricing={() => setSeeingPricing("meter")} />}
        sessions={sessions}
        staffStatuses={staffStatuses}
        copiedAfter={copiedAfter}
        folders={folders}
        openId={openId}
        onOpen={go}
        onNew={() => go(null)}
        onSessionSaved={remember}
        onSessionDeleted={(id) => forgetSessions(new Set([id]))}
        onCopied={openCopy}
        onFolderSaved={rememberFolder}
        onFolderRemoved={forgetFolder}
        onHide={() => setSidebarOpen(false)}
      />
      {sidebarOpen && (
        <>
          <div
            className="sidebar-resize"
            role="separator"
            tabIndex={0}
            aria-label="Resize chat list"
            aria-orientation="vertical"
            aria-controls="session-sidebar"
            aria-valuemin={SIDEBAR_MIN}
            aria-valuemax={SIDEBAR_MAX}
            aria-valuenow={sidebarWidth}
            onPointerDown={(event) => {
              if (event.button !== 0 || !event.isPrimary) return;
              event.preventDefault();
              event.currentTarget.focus({ preventScroll: true });
              event.currentTarget.setPointerCapture(event.pointerId);
              setSidebarDrag({
                pointerId: event.pointerId,
                startX: event.clientX,
                startWidth: sidebarWidth,
              });
            }}
            onPointerMove={(event) => {
              if (sidebarDrag?.pointerId !== event.pointerId) return;
              resizeSidebar(sidebarDrag.startWidth + event.clientX - sidebarDrag.startX);
            }}
            onLostPointerCapture={() => setSidebarDrag(null)}
            onKeyDown={(event) => {
              switch (event.key) {
                case "ArrowLeft":
                  resizeSidebar(sidebarWidth - SIDEBAR_STEP);
                  break;
                case "ArrowRight":
                  resizeSidebar(sidebarWidth + SIDEBAR_STEP);
                  break;
                case "Home":
                  resizeSidebar(SIDEBAR_MIN);
                  break;
                case "End":
                  resizeSidebar(SIDEBAR_MAX);
                  break;
                default:
                  return;
              }
              event.preventDefault();
            }}
          />
          <div className="backdrop" onClick={() => setSidebarOpen(false)} />
        </>
      )}
      <DownloadLock.Provider value={downloadLock}>
        <Chat
          key={`${openId ?? "new"}${adHere ? `:${adHere.request}` : ""}${typedIn ? `:typed-${typedIn.request}` : ""}`}
          startWith={typedIn?.words}
          onTyped={(words) => {
            newChatWords.current = openId === null ? words : "";
          }}
          openAt={adHere?.onScreen ?? null}
          sessionId={openId}
          someoneElses={Boolean(open?.owner_email)}
          staff={account.is_staff}
          fixStatuses={open?.staff_statuses ?? NO_STATUSES}
          staffStatuses={staffStatuses}
          onFixStatusesChanged={(id, picked) => {
            setSessions((all) =>
              all.map((session) =>
                session.id === id ? { ...session, staff_statuses: picked } : session,
              ),
            );
          }}
          onStaffStatusesChanged={statusesChanged}
          onToSend={() => setSeeingToSend(true)}
          onOpenChat={go}
          onNewChat={(id) => {
            go(id);
            // The server made it, so the list hasn't got it yet.
            listSessions()
              .then(setSessions)
              .catch(() => {});
          }}
          onActivity={(person) => setSeeingActivity({ person })}
          back={
            cameFrom
              ? {
                  to: cameFrom.page === "to-send" ? "To send" : "Activity",
                  onPress: () => goBack(cameFrom),
                }
              : undefined
          }
          backFromCard={backFromCard !== null && backFromCard.chat === openId}
          onCardChecked={onCardChecked}
          onSetPassword={setPassword}
          onLimitChanged={setLimit}
          title={heading?.main ?? null}
          titleSite={heading?.site}
          sidebarOpen={sidebarOpen}
          onShowSidebar={() => setSidebarOpen(true)}
          onRightPanel={setRightPanelOpen}
          onTitleChanged={(id, name) => {
            setSessions((all) => {
              const found = all.find((session) => session.id === id);
              return found && found.name !== name
                ? all.map((session) => (session.id === id ? { ...session, name } : session))
                : all;
            });
          }}
          onSent={(sent) => {
            remember(sent.session);
            setOpenId(sent.session.id);
            if (typedIn) void tellToSend(sent, typedIn);
            setStartWith(null);
          }}
          onWaitingChanged={(id, waiting) => {
            setSessions((all) =>
              all.some((session) => session.id === id && (session.waiting ?? false) !== waiting)
                ? all.map((session) => (session.id === id ? { ...session, waiting } : session))
                : all,
            );
          }}
          onFinishedAdShown={(id) => {
            if (!account.is_staff) return;
            // A chat's first finished ad gets the row's copy button without a reload (#1755).
            setSessions((all) =>
              all.some((one) => one.id === id && !one.copyable_ads)
                ? all.map((one) => (one.id === id ? { ...one, copyable_ads: 1 } : one))
                : all,
            );
          }}
          onGone={(id) => forgetSessions(new Set([id]))}
          onAdsReady={(id, ads) => {
            setReady((before) => {
              const kept = before !== null && before.session === id ? before.ads : [];
              const all = [...new Set([...kept, ...ads])];
              return all.length === kept.length ? before : { session: id, ads: all };
            });
          }}
          copiedFrom={copied !== null && copied.id === openId ? copied.from : null}
        />
      </DownloadLock.Provider>
    </div>
  );
}

/** The staff page a chat was opened from, and where on Activity. */
type CameFrom = { page: "to-send" } | { page: "activity"; at: ActivityLink };

/** The tab's title: the page's own, a call to the owner while the open chat waits, or, while
 * the tab is hidden, word that ads of the open chat finished (this wins over waiting). */
const APP_TITLE = "AdForge";
const WAITING_TITLE = "Waiting for you · AdForge";
const AD_READY_TITLE = "Your ad is ready · AdForge";
const ADS_READY_TITLE = "Your ads are ready · AdForge";
