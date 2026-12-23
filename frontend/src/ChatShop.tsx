import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ApiError } from "./api";
import { ChevronIcon } from "./icons";
import {
  chatShop,
  findShops,
  pickShop,
  type ChatAbout,
  type ChatShop,
  type ChatShopAnswer,
  type ShopChoice,
} from "./outreachApi";
import { OpenThread } from "./ShopThread";

/** How often the open chat asks where its email stands. */
const REFRESH_MS = 10_000;
const TYPING_PAUSE_MS = 250;

/** Staff only (ticket #2020): the shop the open chat is about, and once the chat is "Ready to
 * send", where that shop's email stands. `sessionId` is null when there is nothing to ask.
 * Only a chat with a status is asked about again and again: `hasStatus`. */
export function useChatShop(sessionId: string | null, hasStatus: boolean) {
  const [found, setFound] = useState<({ session: string } & ChatShopAnswer) | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const newest = useRef(0);

  const refresh = useCallback(() => {
    const mine = ++newest.current;
    if (sessionId === null) return;
    chatShop(sessionId)
      .then((answer) => {
        if (mine === newest.current) setFound({ session: sessionId, ...answer });
      })
      // It asks again by itself, and the chat works without it.
      .catch(() => {});
  }, [sessionId]);

  useEffect(() => {
    refresh();
    return () => {
      newest.current += 1;
    };
  }, [refresh]);

  useEffect(() => {
    if (!hasStatus) return;
    const asking = window.setInterval(() => {
      if (document.visibilityState !== "hidden") refresh();
    }, REFRESH_MS);
    return () => window.clearInterval(asking);
  }, [refresh, hasStatus]);

  async function pick(thread: number) {
    if (sessionId === null) return;
    const mine = ++newest.current;
    setProblem(null);
    try {
      const answer = await pickShop(sessionId, thread);
      if (mine === newest.current) setFound({ session: sessionId, ...answer });
    } catch (e) {
      setProblem(e instanceof ApiError ? e.message : "Couldn't save the shop. Try again.");
    }
  }

  const mine = found !== null && found.session === sessionId ? found : null;
  const chat = hasStatus ? (mine?.chat ?? null) : null;
  return { chat, about: mine?.about ?? null, problem, pick, refresh };
}

/** "Shop: Oakridge Boards ▾", beside the chat's status: a press picks another shop. */
export function ShopPill({
  shop,
  onPick,
}: {
  shop: ChatShop;
  onPick: (thread: number) => Promise<void>;
}) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  return (
    <>
      <button
        type="button"
        className="chat-shop tap-area"
        aria-haspopup="dialog"
        aria-expanded={anchor !== null}
        title="The shop these ads are for (only admins see this)"
        onClick={(event) => setAnchor(anchor ? null : event.currentTarget)}
      >
        <span>Shop: {shop.shop?.shop ?? "pick one"}</span>
        <ChevronIcon size={14} />
      </button>
      {anchor && (
        <ShopPicker
          anchor={anchor}
          picked={shop.shop?.thread ?? null}
          first={shop.may_be}
          onPick={(thread) => void onPick(thread)}
          onClose={() => setAnchor(null)}
        />
      )}
    </>
  );
}

/** "Oakridge Boards' own chat · tom@oakridge.example", or "For Pine & Thread." */
function whose({ shop, email, own }: ChatAbout): string {
  if (!own) return `For ${shop}.`;
  const name = shop || email;
  const owns = `${name}${/s$/i.test(name) ? "’" : "’s"} own chat`;
  return shop ? `${owns} · ${email}` : owns;
}

/** Under the top bar: whose the chat is or where the shop's email stands, and the way on to
 * the shop's activity and its email thread. */
export function ShopEmailLine({
  shop,
  about,
  problem,
  onToSend,
  onOpenChat,
  onActivity,
}: {
  shop: ChatShop | null;
  about: ChatAbout | null;
  problem: string | null;
  onToSend?: () => void;
  onOpenChat?: (sessionId: string) => void;
  /** Opens Activity on the shop's account. */
  onActivity?: (person: number) => void;
}) {
  if (shop === null && about === null) return null;
  const newer = shop?.newer;
  const person = about?.person ?? null;
  return (
    <p className="chat-shop-line" role="status">
      <span>{problem ?? shop?.why ?? (about && whose(about))}</span>
      {newer && onOpenChat && (
        <button type="button" className="to-send-more tap-area" onClick={() => onOpenChat(newer)}>
          Open the newer chat
        </button>
      )}
      {shop?.state === "waiting" && onToSend && (
        <button type="button" className="to-send-more tap-area" onClick={onToSend}>
          Open To send
        </button>
      )}
      {person !== null && onActivity && (
        <button type="button" className="to-send-more tap-area" onClick={() => onActivity(person)}>
          Their activity
        </button>
      )}
      {about && <OpenThread shop={about.shop || about.email} url={about.open_url || null} />}
    </p>
  );
}

/** The shops AdForge has an email thread with, under the button that opened it, with a box to
 * find one. A pick, Escape or a press elsewhere closes it. */
function ShopPicker({
  anchor,
  picked,
  first,
  onPick,
  onClose,
}: {
  anchor: HTMLButtonElement;
  picked: number | null;
  /** The shops that fit this chat: listed first while nothing is typed. */
  first: ShopChoice[];
  onPick: (thread: number) => void;
  onClose: () => void;
}) {
  const [words, setWords] = useState("");
  const [shops, setShops] = useState<ShopChoice[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [place, setPlace] = useState<{ top: number; left: number } | null>(null);
  const picker = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLInputElement>(null);

  // The top bar gets a button more as the chat loads, which moves the pill.
  useLayoutEffect(() => {
    function putUnderPill() {
      const at = anchor.getBoundingClientRect();
      const width = picker.current?.offsetWidth ?? 0;
      const left = Math.max(8, Math.min(at.right - width, window.innerWidth - width - 8));
      setPlace({ top: at.bottom + 4, left });
    }
    putUnderPill();
    const bar = anchor.parentElement;
    if (!bar) return;
    const moved = new MutationObserver(putUnderPill);
    moved.observe(bar, { childList: true });
    return () => moved.disconnect();
  }, [anchor]);

  const shown = place !== null;
  useEffect(() => {
    if (shown) box.current?.focus();
  }, [shown]);

  useEffect(() => {
    let stale = false;
    const asking = window.setTimeout(
      () => {
        findShops(words)
          .then((found) => {
            if (stale) return;
            setShops(found);
            setFailed(false);
          })
          .catch(() => {
            if (!stale) setFailed(true);
          });
      },
      words === "" ? 0 : TYPING_PAUSE_MS,
    );
    return () => {
      stale = true;
      window.clearTimeout(asking);
    };
  }, [words]);

  useEffect(() => {
    function away(event: MouseEvent) {
      const target = event.target as Node;
      if (!picker.current?.contains(target) && !anchor.contains(target)) onClose();
    }
    // A phone's keyboard changes the height, not the width.
    const width = window.innerWidth;
    const resized = () => {
      if (window.innerWidth !== width) onClose();
    };
    document.addEventListener("mousedown", away);
    window.addEventListener("resize", resized);
    return () => {
      document.removeEventListener("mousedown", away);
      window.removeEventListener("resize", resized);
    };
  }, [anchor, onClose]);

  function keys(event: React.KeyboardEvent) {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      onClose();
      anchor.focus();
      return;
    }
    if (event.key === "Tab") {
      onClose();
      anchor.focus();
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const stops = [...(picker.current?.querySelectorAll<HTMLElement>("input, button") ?? [])];
    const step = event.key === "ArrowDown" ? 1 : -1;
    const at = stops.indexOf(document.activeElement as HTMLElement);
    stops[(at + step + stops.length) % stops.length]?.focus();
  }

  const fits = words === "" ? first : [];
  const rest = (shops ?? []).filter((one) => !fits.some((fit) => fit.thread === one.thread));
  const row = (one: ShopChoice) => (
    <li key={one.thread}>
      <button
        type="button"
        className="menu-item"
        aria-current={one.thread === picked || undefined}
        onClick={() => {
          onClose();
          anchor.focus();
          if (one.thread !== picked) onPick(one.thread);
        }}
      >
        <span className="menu-label">
          {one.shop}
          <small>
            {one.email} · {one.goes_out_on}
          </small>
        </span>
        {one.thread === picked && (
          <span className="menu-check" aria-hidden>
            ✓
          </span>
        )}
      </button>
    </li>
  );
  return createPortal(
    <div
      ref={picker}
      role="dialog"
      aria-label="Pick the shop"
      className="menu shop-picker"
      style={place ?? { visibility: "hidden" }}
      onKeyDown={keys}
    >
      <input
        ref={box}
        type="text"
        aria-label="Find a shop"
        placeholder="Find a shop"
        value={words}
        onChange={(event) => setWords(event.target.value)}
      />
      <div className="shop-picker-list">
        {fits.length > 0 && (
          <>
            <p className="menu-heading">These fit this chat</p>
            <ul role="list">{fits.map(row)}</ul>
            {rest.length > 0 && <p className="menu-heading">All shops</p>}
          </>
        )}
        {rest.length > 0 && <ul role="list">{rest.map(row)}</ul>}
        {failed ? (
          <p role="alert">Couldn’t load the shops. Try again.</p>
        ) : shops === null ? (
          <p role="status">Getting the shops...</p>
        ) : (
          rest.length === 0 &&
          fits.length === 0 && (
            <p role="status">{words ? `No shop matches “${words}”.` : "No email threads yet."}</p>
          )
        )}
      </div>
    </div>,
    document.body,
  );
}
