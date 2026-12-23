import {
  Fragment,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type DragEvent,
  type FormEvent,
  type ReactNode,
} from "react";
import {
  ApiError,
  copySession,
  deleteSession,
  getMessagesSince,
  makeFolder,
  moveFolder,
  moveSession,
  removeFolder,
  renameFolder,
  setFolderStatuses,
  renameSession,
  type Account,
  type Folder,
  type Session,
  type StaffStatus,
} from "./api";
import {
  ChevronIcon,
  FolderIcon,
  FolderPlusIcon,
  MoreIcon,
  PlusIcon,
  SidebarIcon,
  SparkIcon,
} from "./icons";
import { Menu, type MenuChoice } from "./Menu";
import { CopyAdLinksButton } from "./CopyAdLinks";
import { sameIds, StatusChip } from "./StaffNotes";

/** How long a drag rests on a closed folder before it opens. */
const OPEN_ON_HOLD_MS = 600;
/** Where the open folders are remembered between visits, in this browser only. */
const OPEN_FOLDERS_KEY = "adforge.open-folders";
type Removal = { kind: "session" | "folder" | "folder-and-sessions"; id: string };

/** The sessions on the side, called chats on screen: the owner's folders, each holding the
 * folders and sessions filed in it, then every session in no folder, newest first, a way to
 * start another and the one being read. A session has no name until its first message gives
 * it one. Each row has one ⋯ menu: Rename, Duplicate, Move to folder and Delete. A session
 * or a folder is filed by that menu or by dragging it onto a folder, and taken out the same
 * ways; a closed folder held under a drag opens. Staff
 * also see other owners' chats, under each owner's email, below their own. At the foot, the
 * signed-in email and a menu to sign out, and for staff to invite someone; above it, for a
 * limited account, the free-ads meter; under it, Set a password while a shop's own link's
 * account has none. */
export function SessionList({
  account,
  meter,
  onSetPassword,
  onSignOut,
  onInvite,
  onPeople,
  onActivity,
  onToSend,
  onConnections,
  onWriting,
  onOffer,
  onDevNotes,
  sessions,
  staffStatuses = [],
  copiedAfter = {},
  folders,
  openId,
  onOpen,
  onNew,
  onSessionSaved,
  onSessionDeleted,
  onCopied,
  onFolderSaved,
  onFolderRemoved,
  onHide,
}: {
  account: Account;
  /** The free-ads meter, shown above the email (ticket #1585); nothing when not limited. */
  meter?: ReactNode;
  /** Opens "Set a password", for a shop's own link's account that has none (ticket #2026). */
  onSetPassword?: () => void;
  onSignOut: () => void;
  /** Staff only: opens the invite dialog. */
  onInvite?: () => void;
  /** Staff only: opens People, every account with its ads and asks. */
  onPeople?: () => void;
  /** Staff only: opens Activity, what each account did and when. */
  onActivity?: () => void;
  /** Staff only: opens Connections, the mailboxes AdForge reads and answers shops in. */
  onConnections?: () => void;
  /** Staff only: opens To send, the emails to shops that wait for Send. */
  onToSend?: () => void;
  /** Staff only: opens "How I write to shops", the words and rules for emails to shops. */
  onWriting?: () => void;
  /** Staff only: opens the Offer page, the founding offer's words and the Terms. */
  onOffer?: () => void;
  /** Staff only: opens Dev notes, every note on an ad or scene on this machine. */
  onDevNotes?: () => void;
  sessions: Session[];
  /** Staff only: every status a chat or folder can have, for the chips on the rows and the
   * folders' Status menu. */
  staffStatuses?: StaffStatus[];
  /** Copies made from the list stay below their source, including in its day group. */
  copiedAfter?: Record<string, string>;
  folders: Folder[];
  openId: string | null;
  onOpen: (sessionId: string) => void;
  onNew: () => void;
  /** A session the server changed: renamed or filed in another folder. */
  onSessionSaved: (session: Session) => void;
  onSessionDeleted: (sessionId: string) => void;
  onCopied: (original: Session, copy: Session) => void;
  /** A folder made or renamed, or whose statuses changed. */
  onFolderSaved: (folder: Folder) => void;
  onFolderRemoved: (folderId: string, withSessions: boolean) => void | Promise<void>;
  onHide: () => void;
}) {
  const [renaming, setRenaming] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [opened, setOpened] = useState<Set<string>>(readOpenFolders);
  /** The folder whose name is being typed: "new" for one being made at the top, and
   * "new:" and its parent's id for one being made inside a folder. */
  const [naming, setNaming] = useState<string | null>(null);
  const [folderName, setFolderName] = useState("");
  const [removing, setRemoving] = useState<Removal | null>(null);
  const [sendingRemoval, setSendingRemoval] = useState(false);
  /** A folder name on its way to the server, so a second Enter sends nothing. */
  const [savingFolder, setSavingFolder] = useState(false);
  const [menu, setMenu] = useState<{ anchor: HTMLElement; for: string } | null>(null);
  /** What is being dragged: a session's id, or "folder:" and a folder's id. */
  const [dragging, setDraggingState] = useState<string | null>(null);
  // Drag events can come faster than the list redraws, so the drop zones read this.
  const draggingNow = useRef<string | null>(null);
  function setDragging(key: string | null) {
    draggingNow.current = key;
    setDraggingState(key);
    if (key === null) holdOpen(null);
  }
  /** The closed folder a drag is held over, which opens after a moment, as in a file
   * manager. */
  const hovering = useRef<{ folderId: string; timer: number } | null>(null);
  function holdOpen(folderId: string | null) {
    if (hovering.current?.folderId === folderId) return;
    if (hovering.current) window.clearTimeout(hovering.current.timer);
    hovering.current =
      folderId === null
        ? null
        : { folderId, timer: window.setTimeout(() => open(folderId), OPEN_ON_HOLD_MS) };
  }
  useEffect(() => () => holdOpen(null), []); // eslint-disable-line react-hooks/exhaustive-deps
  const [dropOn, setDropOn] = useState<string | null>(null);
  const [copyable, setCopyable] = useState<Set<Session>>(() => new Set());
  /** Sessions whose copy is being made, so Duplicate can't be pressed twice. */
  const [duplicating, setDuplicating] = useState<Set<string>>(() => new Set());
  const checkedForCopy = useRef(new WeakSet<Session>());

  // The list carries no message count. Check only rows the owner reaches; touch screens
  // show actions without hover, so check their rows when they appear. A saved session is
  // a new object and gets checked again, including after its first message is sent.
  const checkCopy = useCallback((session: Session) => {
    if (checkedForCopy.current.has(session)) return;
    checkedForCopy.current.add(session);
    void getMessagesSince(session.id, 0)
      .then(({ messages }) => {
        if (messages.length > 0) setCopyable((now) => new Set(now).add(session));
      })
      .catch(() => {
        checkedForCopy.current.delete(session);
        setError("Couldn't check whether this chat can be duplicated. Try again.");
      });
  }, []);

  useEffect(() => {
    if (window.matchMedia?.("(hover: none)").matches) sessions.forEach(checkCopy);
  }, [sessions, checkCopy]);

  useEffect(() => {
    try {
      localStorage.setItem(OPEN_FOLDERS_KEY, JSON.stringify([...opened]));
    } catch {
      // Storage is off, as in a private window: folders just start closed next time.
    }
  }, [opened]);

  // Each folder's statuses as the server last saved them, and the newest ticks: saves go one
  // at a time per folder, and one that fails puts back what was saved.
  const folderStatusesSaved = useRef(new Map<string, number[]>());
  const folderStatusesWanted = useRef(new Map<string, number[]>());
  const folderStatusesSaving = useRef(new Set<string>());
  // The folders as they are now, so a status save that ends late doesn't put back an old name.
  const latestFolders = useRef(folders);
  useEffect(() => {
    latestFolders.current = folders;
  }, [folders]);

  /** Shows these statuses on the folder as it is now, if it is still there. */
  function showFolderStatuses(id: string, statuses: number[]) {
    const now = latestFolders.current.find((one) => one.id === id);
    if (now !== undefined) onFolderSaved({ ...now, staff_statuses: statuses });
  }

  function tickFolderStatuses(folder: Folder, next: number[]) {
    const id = folder.id;
    const now = folder.staff_statuses ?? [];
    if (!folderStatusesSaving.current.has(id)) folderStatusesSaved.current.set(id, now);
    // Kept in the menu's order, whatever order they were ticked in.
    const ordered = staffStatuses.map((one) => one.id).filter((one) => next.includes(one));
    folderStatusesWanted.current.set(id, ordered);
    onFolderSaved({ ...folder, staff_statuses: ordered });
    void saveFolderStatuses(id);
  }

  async function saveFolderStatuses(id: string) {
    if (folderStatusesSaving.current.has(id)) return;
    folderStatusesSaving.current.add(id);
    try {
      for (;;) {
        const sending = folderStatusesWanted.current.get(id) ?? [];
        if (sameIds(sending, folderStatusesSaved.current.get(id) ?? [])) break;
        await setFolderStatuses(id, sending);
        folderStatusesSaved.current.set(id, sending);
      }
      // A rename answered during the save can carry the older statuses: show the saved ones.
      showFolderStatuses(id, folderStatusesSaved.current.get(id) ?? []);
      setError(null);
    } catch {
      const saved = folderStatusesSaved.current.get(id) ?? [];
      folderStatusesWanted.current.set(id, saved);
      showFolderStatuses(id, saved);
      setError("Couldn't save the folder's status. Try again.");
    } finally {
      folderStatusesSaving.current.delete(id);
    }
  }

  function failed(e: unknown) {
    setError(e instanceof ApiError ? e.message : "Couldn't reach the server. Try again.");
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (renaming === null) return;
    try {
      onSessionSaved(await renameSession(renaming, name));
      setRenaming(null);
      setError(null);
    } catch (e) {
      failed(e);
    }
  }

  function open(folderId: string) {
    setOpened((now) => new Set(now).add(folderId));
  }

  function toggle(folderId: string) {
    setOpened((now) => {
      const next = new Set(now);
      if (!next.delete(folderId)) next.add(folderId);
      return next;
    });
  }

  async function file(sessionId: string, folderId: string | null) {
    const session = sessions.find((one) => one.id === sessionId);
    if (session === undefined || (session.folder ?? null) === folderId) return;
    try {
      onSessionSaved(await moveSession(sessionId, folderId));
      if (folderId !== null) open(folderId);
      setError(null);
    } catch (e) {
      failed(e);
    }
  }

  /** Copies a session at once; the copy opens below it. A refusal, as while something in
   * it is still being made, shows the server's reason and changes nothing. */
  async function duplicate(session: Session) {
    if (duplicating.has(session.id)) return;
    setDuplicating((now) => new Set(now).add(session.id));
    setError(null);
    try {
      onCopied(session, await copySession(session.id));
    } catch (e) {
      failed(e);
    } finally {
      setDuplicating((now) => {
        const next = new Set(now);
        next.delete(session.id);
        return next;
      });
    }
  }

  /** Moves a folder inside another, or to the top with null, unless it is there already. */
  async function shelve(folderId: string, parent: string | null) {
    const folder = folders.find((one) => one.id === folderId);
    if (folder === undefined || placeOfFolder(folder) === parent) return;
    if (parent !== null && insideOf(folderId).has(parent)) return;
    try {
      onFolderSaved(await moveFolder(folderId, parent));
      if (parent !== null) open(parent);
      setError(null);
    } catch (e) {
      failed(e);
    }
  }

  function startNaming(folder: Folder | null, inside: string | null = null) {
    setNaming(folder?.id ?? (inside === null ? "new" : `new:${inside}`));
    setFolderName(folder?.name ?? "");
    if (inside !== null) open(inside);
    setRemoving(null);
    setError(null);
  }

  function stopNaming() {
    setNaming(null);
    setError(null);
  }

  async function saveFolder(event: FormEvent) {
    event.preventDefault();
    if (naming === null || savingFolder) return;
    const trimmed = folderName.trim();
    if (trimmed === "") return stopNaming();
    setSavingFolder(true);
    try {
      const saved =
        naming === "new"
          ? await makeFolder(trimmed)
          : naming.startsWith("new:")
            ? await makeFolder(trimmed, naming.slice("new:".length))
            : await renameFolder(naming, trimmed);
      onFolderSaved(saved);
      stopNaming();
    } catch (e) {
      failed(e);
    } finally {
      setSavingFolder(false);
    }
  }

  function confirmRemoval(removal: Removal) {
    if (sendingRemoval) return;
    setNaming(null);
    setRemoving(removal);
    setError(null);
  }

  async function remove(removal: Removal) {
    if (sendingRemoval) return;
    setSendingRemoval(true);
    try {
      const { id, kind } = removal;
      if (kind === "session") {
        await deleteSession(id);
        onSessionDeleted(id);
      } else {
        const withSessions = kind === "folder-and-sessions";
        await removeFolder(id, withSessions);
        setOpened((now) => {
          const next = new Set(now);
          next.delete(id);
          return next;
        });
        await onFolderRemoved(id, withSessions);
      }
      setRemoving(null);
      setError(null);
    } catch (e) {
      failed(e);
    } finally {
      setSendingRemoval(false);
    }
  }

  function confirmation(removal: Removal, label: string, description: string) {
    return (
      <div className="sidebar-confirmation" role="group" aria-label={label}>
        <p>{description}</p>
        <div className="sidebar-confirmation-actions">
          <button
            className="text-button"
            disabled={sendingRemoval}
            onClick={() => {
              setRemoving(null);
              setError(null);
            }}
          >
            Cancel
          </button>
          <button
            className="text-button danger"
            disabled={sendingRemoval}
            onClick={() => void remove(removal)}
          >
            {removal.kind === "folder" ? "Remove" : "Delete"}
          </button>
        </div>
      </div>
    );
  }

  const ordered = useMemo(
    () =>
      [...folders].sort((a, b) =>
        a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" }),
      ),
    [folders],
  );
  const known = new Set(folders.map((folder) => folder.id));
  // A folder whose parent the list doesn't know yet shows at the top rather than vanishing.
  const placeOfFolder = (folder: Folder) =>
    folder.parent && known.has(folder.parent) ? folder.parent : null;
  const foldersIn = (parent: string | null) =>
    ordered.filter((folder) => placeOfFolder(folder) === parent);
  /** The folder and every folder inside it, at any depth. */
  function insideOf(folderId: string): Set<string> {
    const found = new Set([folderId]);
    for (let level = [folderId]; level.length > 0;) {
      level = folders
        .filter((one) => one.parent && level.includes(one.parent) && !found.has(one.id))
        .map((one) => one.id);
      level.forEach((id) => found.add(id));
    }
    return found;
  }
  /** Every folder, each followed by the folders inside it, with its path ("A / B"). */
  const tree: { folder: Folder; path: string }[] = [];
  (function walk(parent: string | null, path: string) {
    for (const folder of foldersIn(parent)) {
      const named = path ? `${path} / ${folder.name}` : folder.name;
      tree.push({ folder, path: named });
      walk(folder.id, named);
    }
  })(null, "");
  // Folders are the signed-in person's own, so only their own chats are filed in them.
  const own = sessions.filter((one) => !one.owner_email);
  const others = ownersOf(sessions);
  const inFolder = (folderId: string) => own.filter((one) => one.folder === folderId);
  const chatsInside = (folderId: string) => {
    const inside = insideOf(folderId);
    return own.filter((one) => one.folder && inside.has(one.folder)).length;
  };
  // A session whose folder the list doesn't know yet shows loose rather than vanishing.
  const loose = own.filter((one) => !one.folder || !known.has(one.folder));
  /** Where a dragged session or folder is now: its folder, or null for none. */
  function placeOf(key: string | null): string | null {
    if (key?.startsWith("folder:")) {
      const folder = folders.find((one) => `folder:${one.id}` === key);
      return folder ? placeOfFolder(folder) : null;
    }
    const folder = sessions.find((one) => one.id === key)?.folder ?? null;
    return folder !== null && known.has(folder) ? folder : null;
  }
  const draggedFrom = placeOf(dragging);

  /** A dragged session or folder may be dropped on a folder, or on the loose list (null),
   * unless it is already there; a folder never goes inside itself. */
  function dragOver(event: DragEvent, target: string | null) {
    const moving = draggingNow.current;
    if (moving === null) return;
    // Handled here, so the sidebar's own handler below doesn't clear the highlight, and an
    // outer folder doesn't take a drop meant for one inside it.
    event.stopPropagation();
    const intoItself =
      moving.startsWith("folder:") &&
      target !== null &&
      insideOf(moving.slice("folder:".length)).has(target);
    holdOpen(target !== null && !intoItself && !opened.has(target) ? target : null);
    if (intoItself || placeOf(moving) === target) return setDropOn(null);
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
    setDropOn(target ?? "loose");
  }

  function drop(event: DragEvent, target: string | null) {
    event.preventDefault();
    event.stopPropagation();
    const moving = draggingNow.current;
    if (moving?.startsWith("folder:")) void shelve(moving.slice("folder:".length), target);
    else if (moving !== null) void file(moving, target);
    setDragging(null);
    setDropOn(null);
  }

  function sessionRow(session: Session) {
    const active = session.id === openId;
    const confirming = removing?.kind === "session" && removing.id === session.id;
    const menuOpen = menu?.for === session.id;
    const theirs = Boolean(session.owner_email);
    const picked = session.staff_statuses ?? [];
    const chips = staffStatuses.filter((one) => picked.includes(one.id));
    return (
      <li
        key={session.id}
        className={`session-item${active ? " active" : ""}${session.id === dragging ? " dragging" : ""}${confirming ? " confirming" : ""}`}
        onMouseEnter={() => checkCopy(session)}
        onFocus={() => checkCopy(session)}
      >
        {renaming === session.id ? (
          <form className="rename-form" onSubmit={save}>
            <input
              aria-label="Chat name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") setRenaming(null);
              }}
              autoFocus
            />
            <button type="submit" className="text-button primary">
              Save
            </button>
          </form>
        ) : (
          <>
            <button
              className="session-open"
              onClick={() => onOpen(session.id)}
              aria-current={active}
              title={session.name || "Untitled"}
              draggable={!theirs}
              onDragStart={(event) => {
                setDragging(session.id);
                event.dataTransfer?.setData("text/plain", session.id);
                if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
              }}
              onDragEnd={() => {
                setDragging(null);
                setDropOn(null);
              }}
            >
              <span className="session-name">{sessionTitle(session)}</span>
              {chips.map((one) => (
                <Fragment key={one.id}>
                  {" "}
                  <StatusChip status={one} />
                </Fragment>
              ))}
              {/* The space keeps the words apart in the row's name; flex layout hides it. */}
              {session.waiting && (
                <>
                  {" "}
                  <span className="session-waiting">Waiting</span>
                </>
              )}
            </button>
            {duplicating.has(session.id) && (
              <span className="spinner session-spinner" role="img" aria-label="Duplicating" />
            )}
            {(session.copyable_ads ?? 0) > 0 && <CopyAdLinksButton sessionId={session.id} />}
            <button
              className={`icon-button tap-area${menuOpen ? " pressed" : ""}`}
              aria-label="Chat options"
              title="Chat options"
              aria-haspopup="menu"
              aria-expanded={menuOpen}
              onClick={(event) => {
                checkCopy(session);
                setMenu(menuOpen ? null : { anchor: event.currentTarget, for: session.id });
              }}
            >
              <MoreIcon />
            </button>
          </>
        )}
        {confirming &&
          confirmation(
            removing,
            "Delete chat",
            "Delete this chat? It will be gone from your list.",
          )}
      </li>
    );
  }

  function nameForm(label: string) {
    return (
      <form className="rename-form folder-name-form" onSubmit={saveFolder}>
        <FolderIcon size={15} />
        <input
          aria-label="Folder name"
          placeholder={label}
          value={folderName}
          maxLength={100}
          onChange={(e) => setFolderName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") stopNaming();
          }}
          autoFocus
        />
        <button type="submit" className="text-button primary" disabled={savingFolder}>
          Save
        </button>
      </form>
    );
  }

  /** A folder's row, and when it is open, the folders and then the chats inside it. */
  function folderItem(folder: Folder) {
    const members = inFolder(folder.id);
    const children = foldersIn(folder.id);
    const isOpen = opened.has(folder.id);
    const total = chatsInside(folder.id);
    const count = chatCount(total);
    const parent = folders.find((one) => one.id === placeOfFolder(folder));
    const movedUp = [
      ...(members.length > 0 ? [chatCount(members.length)] : []),
      ...(children.length > 0
        ? [`${children.length} folder${children.length === 1 ? "" : "s"}`]
        : []),
    ];
    const one = movedUp.length === 1 && members.length + children.length === 1;
    const key = `folder:${folder.id}`;
    return (
      <li
        key={folder.id}
        className={`folder-item${dropOn === folder.id ? " drop-target" : ""}${isOpen ? " open" : ""}${dragging === key ? " dragging" : ""}`}
        onDragOver={(event) => dragOver(event, folder.id)}
        onDrop={(event) => drop(event, folder.id)}
      >
        {naming === folder.id ? (
          nameForm("Folder name")
        ) : (
          <div className="folder-row">
            <button
              className="folder-toggle"
              aria-label={`${folder.name}, ${count}`}
              aria-expanded={isOpen}
              title={folder.name}
              onClick={() => toggle(folder.id)}
              draggable
              onDragStart={(event) => {
                event.stopPropagation();
                setDragging(key);
                event.dataTransfer?.setData("text/plain", folder.name);
                if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
              }}
              onDragEnd={() => {
                setDragging(null);
                setDropOn(null);
              }}
            >
              <span className="folder-chevron">
                <ChevronIcon size={14} />
              </span>
              <FolderIcon size={15} />
              <span className="folder-name">{folder.name}</span>
              {staffStatuses
                .filter((one) => folder.staff_statuses?.includes(one.id))
                .map((one) => (
                  <Fragment key={one.id}>
                    {" "}
                    <StatusChip status={one} />
                  </Fragment>
                ))}
              <span className="folder-count">{total}</span>
            </button>
            <button
              className={`icon-button tap-area${menu?.for === key ? " pressed" : ""}`}
              aria-label="Folder options"
              title="Folder options"
              aria-haspopup="menu"
              aria-expanded={menu?.for === key}
              onClick={(event) =>
                setMenu(menu?.for === key ? null : { anchor: event.currentTarget, for: key })
              }
            >
              <MoreIcon />
            </button>
          </div>
        )}
        {removing?.id === folder.id &&
          removing.kind === "folder" &&
          confirmation(
            removing,
            "Remove folder",
            `Remove “${folder.name}”? ${
              movedUp.length === 0
                ? "It's empty."
                : `Its ${movedUp.join(" and ")} ${
                    parent
                      ? `${one ? "moves" : "move"} into “${parent.name}”`
                      : `${one ? "stays" : "stay"}, outside any folder`
                  }.${children.length > 0 ? " A folder whose name is taken there gets a number." : ""}`
            }`,
          )}
        {removing?.id === folder.id &&
          removing.kind === "folder-and-sessions" &&
          confirmation(
            removing,
            "Delete folder and its chats",
            `Delete this folder${children.length > 0 ? ", the folders inside it" : ""} and its ${count}? They will be gone from your list.`,
          )}
        {isOpen && (
          <>
            {naming === `new:${folder.id}` && nameForm("Folder name")}
            {children.length > 0 && (
              <ul aria-label={`Folders in ${folder.name}`} className="folder-list in-folder">
                {children.map(folderItem)}
              </ul>
            )}
            {members.length > 0 && (
              <ul aria-label={folder.name} className="session-list in-folder">
                {members.map(sessionRow)}
              </ul>
            )}
            {members.length === 0 && children.length === 0 && naming !== `new:${folder.id}` && (
              <p className="folder-empty">Empty</p>
            )}
          </>
        )}
      </li>
    );
  }

  function menuChoices(key: string): MenuChoice[] {
    if (key === ACCOUNT_MENU) {
      return [
        ...(onInvite ? [{ kind: "item" as const, label: "Invite someone", onPick: onInvite }] : []),
        ...(onPeople ? [{ kind: "item" as const, label: "People", onPick: onPeople }] : []),
        ...(onActivity ? [{ kind: "item" as const, label: "Activity", onPick: onActivity }] : []),
        ...(onOffer ? [{ kind: "item" as const, label: "Offer", onPick: onOffer }] : []),
        ...(onToSend ? [{ kind: "item" as const, label: "To send", onPick: onToSend }] : []),
        ...(onConnections
          ? [{ kind: "item" as const, label: "Connections", onPick: onConnections }]
          : []),
        ...(onWriting
          ? [{ kind: "item" as const, label: "How I write to shops", onPick: onWriting }]
          : []),
        ...(onDevNotes ? [{ kind: "item" as const, label: "Dev notes", onPick: onDevNotes }] : []),
        { kind: "item", label: "Sign out", onPick: onSignOut },
      ];
    }
    const folder = folders.find((one) => `folder:${one.id}` === key);
    if (folder !== undefined) {
      const count = chatsInside(folder.id);
      const inside = insideOf(folder.id);
      const parent = placeOfFolder(folder);
      const places = tree.filter(({ folder: one }) => !inside.has(one.id));
      const picked = folder.staff_statuses ?? [];
      const statusMenu: MenuChoice[] =
        account.is_staff && staffStatuses.length > 0
          ? [
              {
                kind: "submenu",
                label: "Status",
                choices: [
                  { kind: "heading", label: "Statuses (only admins see these)" },
                  ...staffStatuses.map((one): MenuChoice => {
                    const on = picked.includes(one.id);
                    return {
                      kind: "check",
                      label: one.name,
                      tone: one.tone,
                      checked: on,
                      onPick: () =>
                        tickFolderStatuses(
                          folder,
                          on ? picked.filter((id) => id !== one.id) : [...picked, one.id],
                        ),
                    };
                  }),
                  { kind: "separator" },
                  {
                    kind: "item",
                    label: "No status",
                    disabled: picked.length === 0,
                    onPick: () => tickFolderStatuses(folder, []),
                  },
                ],
              },
            ]
          : [];
      return [
        { kind: "item", label: "New folder inside", onPick: () => startNaming(null, folder.id) },
        { kind: "item", label: "Rename folder", onPick: () => startNaming(folder) },
        ...statusMenu,
        ...(places.length > 0 || parent !== null
          ? [
              {
                kind: "submenu" as const,
                label: "Move to folder",
                choices: [
                  ...places.map(({ folder: one, path }): MenuChoice => ({
                    kind: "radio",
                    label: path,
                    checked: one.id === parent,
                    onPick: () => void shelve(folder.id, one.id),
                  })),
                  ...(parent !== null
                    ? [
                        {
                          kind: "radio" as const,
                          label: "No folder",
                          checked: false,
                          onPick: () => void shelve(folder.id, null),
                        },
                      ]
                    : []),
                ],
              },
            ]
          : []),
        {
          kind: "item",
          label: "Remove folder",
          danger: true,
          onPick: () => confirmRemoval({ kind: "folder", id: folder.id }),
        },
        ...(count > 0
          ? [
              {
                kind: "item" as const,
                label: `Delete folder and its ${chatCount(count)}`,
                danger: true,
                onPick: () => confirmRemoval({ kind: "folder-and-sessions", id: folder.id }),
              },
            ]
          : []),
      ];
    }
    const session = sessions.find((one) => one.id === key);
    if (session === undefined) return [];
    const current = session.folder ?? null;
    return [
      {
        kind: "item",
        label: "Rename",
        onPick: () => {
          setRenaming(session.id);
          setName(session.name);
        },
      },
      ...(copyable.has(session)
        ? [
            {
              kind: "item" as const,
              label: "Duplicate",
              disabled: duplicating.has(session.id),
              onPick: () => void duplicate(session),
            },
          ]
        : []),
      ...(ordered.length > 0 && !session.owner_email
        ? [
            {
              kind: "submenu" as const,
              label: "Move to folder",
              choices: [
                ...tree.map(({ folder, path }): MenuChoice => ({
                  kind: "radio",
                  label: path,
                  checked: folder.id === current,
                  onPick: () => void file(session.id, folder.id),
                })),
                ...(current !== null && known.has(current)
                  ? [
                      {
                        kind: "radio" as const,
                        label: "No folder",
                        checked: false,
                        onPick: () => void file(session.id, null),
                      },
                    ]
                  : []),
              ],
            },
          ]
        : []),
      {
        kind: "item",
        label: "Delete",
        danger: true,
        onPick: () => confirmRemoval({ kind: "session", id: session.id }),
      },
    ];
  }

  const groups = groupByDay(loose, copiedAfter);
  const closeMenu = () => setMenu(null);

  return (
    <nav
      id="session-sidebar"
      aria-label="Chats"
      data-area="Chat list"
      className="sidebar"
      // A drag over no place to drop it (dragover fires all the time a drag goes on)
      // takes the highlight off; so does one leaving the sidebar.
      onDragOver={() => {
        setDropOn(null);
        holdOpen(null);
      }}
      onDragLeave={(event) => {
        const box = event.currentTarget.getBoundingClientRect();
        const { clientX: x, clientY: y } = event;
        if (x <= box.left || x >= box.right || y <= box.top || y >= box.bottom) {
          setDropOn(null);
          holdOpen(null);
        }
      }}
    >
      <div className="sidebar-inner">
        <div className="brand">
          <span className="brand-mark">
            <SparkIcon size={16} />
          </span>
          <span className="brand-name">AdForge</span>
          <span className="brand-spacer" />
          <button
            className="icon-button tap-area"
            onClick={onHide}
            aria-label="Hide chats"
            title="Hide chats"
          >
            <SidebarIcon />
          </button>
        </div>

        <button className="new-session tap-area" onClick={onNew}>
          <PlusIcon size={16} />
          New chat
        </button>

        {error && (
          <p role="alert" className="notice info" style={{ marginTop: 10 }}>
            {error}
          </p>
        )}

        <div className="session-groups">
          <div className="session-group-title folders-title">
            <span>Folders</span>
            <button
              className="icon-button small tap-area"
              aria-label="New folder"
              title="New folder"
              onClick={() => startNaming(null)}
            >
              <FolderPlusIcon size={15} />
            </button>
          </div>
          {naming === "new" && nameForm("Folder name")}
          <ul aria-label="Folders" className="folder-list">
            {foldersIn(null).map(folderItem)}
          </ul>

          <section
            aria-label="Not in a folder"
            className={`loose-sessions${dropOn === "loose" ? " drop-target" : ""}`}
            onDragOver={(event) => dragOver(event, null)}
            onDrop={(event) => drop(event, null)}
          >
            {dragging !== null && draggedFrom !== null && (
              <div className="drop-hint">Drop here to take it out of its folder</div>
            )}
            {groups.map(([title, members]) => (
              <div key={title}>
                <div className="session-group-title">{title}</div>
                <ul aria-label={title} className="session-list">
                  {members.map(sessionRow)}
                </ul>
              </div>
            ))}
          </section>

          {others.map(([email, members]) => (
            <section key={email} aria-label={email} className="owner-sessions">
              <div className="session-group-title owner-title" title={email}>
                {email}
              </div>
              <ul className="session-list">{members.map(sessionRow)}</ul>
            </section>
          ))}
        </div>

        {meter}
        <div className="account-row">
          <span className="account-email" title={account.email}>
            {account.email}
          </span>
          <button
            className={`icon-button tap-area${menu?.for === ACCOUNT_MENU ? " pressed" : ""}`}
            aria-label="Account options"
            title="Account options"
            aria-haspopup="menu"
            aria-expanded={menu?.for === ACCOUNT_MENU}
            onClick={(event) =>
              setMenu(
                menu?.for === ACCOUNT_MENU
                  ? null
                  : { anchor: event.currentTarget, for: ACCOUNT_MENU },
              )
            }
          >
            <MoreIcon />
          </button>
        </div>
        {onSetPassword && (
          <button type="button" className="set-password-button tap-area" onClick={onSetPassword}>
            Set a password
          </button>
        )}
      </div>
      {menu && (
        <Menu
          anchor={menu.anchor}
          label={
            menu.for === ACCOUNT_MENU
              ? "Account options"
              : menu.for.startsWith("folder:")
                ? "Folder options"
                : "Chat options"
          }
          choices={menuChoices(menu.for)}
          onClose={closeMenu}
        />
      )}
    </nav>
  );
}

/** The menu key of the account menu at the foot of the sidebar. */
const ACCOUNT_MENU = "account";

/** Other owners' chats, for staff: each owner's email with their chats, newest first as
 * given, owners in email order. */
function ownersOf(sessions: Session[]): [string, Session[]][] {
  const byOwner = new Map<string, Session[]>();
  for (const session of sessions) {
    if (!session.owner_email) continue;
    byOwner.set(session.owner_email, [...(byOwner.get(session.owner_email) ?? []), session]);
  }
  return [...byOwner].sort(([a], [b]) => a.localeCompare(b));
}

function chatCount(count: number): string {
  return `${count} chat${count === 1 ? "" : "s"}`;
}

/** The folders left open last time, or none. */
function readOpenFolders(): Set<string> {
  try {
    const kept: unknown = JSON.parse(localStorage.getItem(OPEN_FOLDERS_KEY) ?? "[]");
    return new Set(Array.isArray(kept) ? kept.map(String) : []);
  } catch {
    return new Set();
  }
}

/** What a session is called on screen. The server names it after the first thing the owner
 * typed, which is usually the product's link, and links all look alike, so a name that
 * starts with one shows the product the link names and the shop. The idea can follow either
 * the link or the product name. Any other name shows as it is. */
export function sessionTitleParts(session: Session): { main: string; site?: string } {
  if (session.name === "") return { main: "Untitled" };
  const [first] = session.name.split(" ");
  if (!/^(https?:\/\/|www\.)/i.test(first)) return { main: session.name };
  let link: URL;
  try {
    link = new URL(/^www\./i.test(first) ? `https://${first}` : first);
  } catch {
    return { main: session.name };
  }
  // Keep the shop as typed, including Unicode, with any credentials and port left out.
  const authority = first.replace(/^https?:\/\//i, "").split(/[/?#\\]/)[0];
  const host = authority.slice(authority.lastIndexOf("@") + 1);
  const site = host.startsWith("[")
    ? host.slice(0, host.indexOf("]") + 1)
    : host.split(":")[0].replace(/^www\./i, "");
  const product = productIn(link.pathname);
  const ideaStart = session.name.indexOf(" · ", first.length);
  const idea = ideaStart === -1 ? "" : session.name.slice(ideaStart);
  return product ? { main: product + idea, site } : { main: site + idea };
}

export function sessionTitle(session: Session): string {
  const { main, site } = sessionTitleParts(session);
  return site ? `${main} · ${site}` : main;
}

/** Path parts that say where a product is, not which. */
const NOT_A_PRODUCT = new Set([
  "products",
  "product",
  "p",
  "dp",
  "gp",
  "ip",
  "item",
  "items",
  "itm",
  "listing",
  "ref",
  "shop",
]);

/** A code, not a name: "B07X4Q2ABC", "A-87654321", "123456789". */
const CODE = /^[a-z]{0,3}[-_]?\d[\da-z]*$/i;

/** The product a link's path names, in words: its last part that is a name, as
 * "/products/mens-tree-runners" or "/Bamboo-Toothbrush/dp/B07X4Q2ABC". A word the server
 * cut short ("…") is left out. Null for none. */
function productIn(path: string): string | null {
  const names = path
    .split("/")
    .map((part) => decoded(part).replace(/\.html?$/i, ""))
    .filter(
      (part) =>
        /[a-z]/i.test(part) &&
        !part.includes("=") &&
        !CODE.test(part) &&
        !NOT_A_PRODUCT.has(part.toLowerCase()),
    )
    .map((part) => part.split(/[-_ ]+/).filter((word) => word !== "" && !word.endsWith("…")))
    .filter((words) => words.length > 0);
  const named = names.at(-1);
  if (named === undefined) return null;
  return named.map((word) => word[0].toUpperCase() + word.slice(1)).join(" ");
}

/** A path part as typed, its %-escapes read; one with a broken escape is kept as it is. */
function decoded(part: string): string {
  try {
    return decodeURIComponent(part);
  } catch {
    return part;
  }
}

/** Sessions under one heading per local day, newest day first: Today, Yesterday, then the
 * date ("Thu, Dec 3", with the year when it isn't this year), each newest first as given. A
 * copy stays under the day of the chat it was copied after. */
function groupByDay(
  sessions: Session[],
  copiedAfter: Record<string, string>,
): [string, Session[]][] {
  const now = new Date();
  const today = startOfDay(now);
  // Half a day back is always in yesterday, however long the clock change made it.
  const yesterday = startOfDay(new Date(today - 12 * 60 * 60 * 1000));
  const byDay = new Map<number, Session[]>();
  const dayOf = new Map<string, number>();
  for (const session of sessions) {
    // A session made later than now, by a clock ahead of this one, counts as today.
    const day =
      dayOf.get(copiedAfter[session.id]) ??
      Math.min(startOfDay(new Date(session.created_at)), today);
    byDay.set(day, [...(byDay.get(day) ?? []), session]);
    dayOf.set(session.id, day);
  }
  return [...byDay.entries()]
    .sort(([a], [b]) => b - a)
    .map(([day, members]) => [dayTitle(day, today, yesterday, now.getFullYear()), members]);
}

/** Midnight at the start of the local day the moment falls in, in milliseconds. */
function startOfDay(at: Date): number {
  return new Date(at.getFullYear(), at.getMonth(), at.getDate()).getTime();
}

function dayTitle(day: number, today: number, yesterday: number, thisYear: number): string {
  if (day === today) return "Today";
  if (day === yesterday) return "Yesterday";
  const date = new Date(day);
  return date.toLocaleDateString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    ...(date.getFullYear() === thisYear ? {} : { year: "numeric" }),
  });
}
