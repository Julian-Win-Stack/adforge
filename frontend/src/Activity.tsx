import { useEffect, useState } from "react";
import { ApiError } from "./api";
import { activityLinks, type ActivityLinks } from "./activityApi";
import { ACTIVITY_REFRESH_MS, When } from "./activityParts";
import { CloseIcon } from "./icons";
import { InTheAppTab } from "./InTheApp";
import { SentDaysTab } from "./SentDays";
import { ShopChatsTab } from "./ShopChats";
import { ShopsTab } from "./Shops";

/** Where Activity opens: an address gives `/activity`, or `/activity/<user id>` on that person's
 * timeline; the way back from a chat gives the tab and the open shop too. */
export type ActivityLink = {
  /** The account whose timeline is open. */
  person: number | null;
  tab?: Tab;
  /** The key of the open shop; without it, the shop the account is. */
  shop?: string | null;
  /** The day the open shop was picked on, on By day: "2026-12-30". */
  day?: string;
  /** The chat whose messages are open on Chats. */
  chat?: string;
};

export function activityInPath(): ActivityLink | null {
  const found = window.location.pathname.match(/^\/activity(?:\/(\d+))?\/?$/);
  return found ? { person: found[1] ? Number(found[1]) : null } : null;
}

type Tab = "app" | "shops" | "days" | "chats" | "links";

const TABS: [Tab, string][] = [
  ["app", "In the app"],
  ["shops", "Shops"],
  ["days", "By day"],
  ["chats", "Chats"],
  ["links", "Sign-up links"],
];

/** Staff only (spec #1766): the shops with an account and when each last came, every shop with
 * what it did with the videos it was sent and in the app, the videos by the day they were sent, the chats of the shops, and the sign-up links. */
export function ActivityDialog({
  start,
  onClose,
  onOpenChat,
  onToSend,
}: {
  start: ActivityLink;
  onClose: () => void;
  /** `at` is where Activity stood, for the way back from the chat. */
  onOpenChat: (sessionId: string, at: ActivityLink) => void;
  onToSend: () => void;
}) {
  // An address that names an account opens it on Shops.
  const first = start.tab ?? (start.person === null ? "app" : "shops");
  const [tab, setTab] = useState<Tab>(first);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    return () => before?.focus();
  }, []);

  function openChat(sessionId: string, at: ActivityLink) {
    onClose();
    onOpenChat(sessionId, at);
  }

  function toSend() {
    onClose();
    onToSend();
  }

  // Only the tab Activity opens on opens on a shop.
  const startOf = (one: Tab): ActivityLink => (first === one ? start : { person: null });

  return (
    <div className="dialog-backdrop" onMouseDown={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Activity"
        className="invite-dialog activity-dialog"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            onClose();
          }
        }}
      >
        <div className="invite-dialog-head">
          <h2>Activity</h2>
          <button
            type="button"
            className="icon-button tap-area"
            aria-label="Close"
            onClick={onClose}
          >
            <CloseIcon size={14} />
          </button>
        </div>
        <div className="activity-tabs" role="tablist" aria-label="Activity views">
          {TABS.map(([one, words]) => (
            <button
              key={one}
              type="button"
              role="tab"
              className="activity-tab tap-area"
              aria-selected={tab === one}
              onClick={() => setTab(one)}
            >
              {words}
            </button>
          ))}
        </div>
        {tab === "app" ? (
          <InTheAppTab start={startOf("app")} onOpenChat={openChat} onToSend={toSend} />
        ) : tab === "shops" ? (
          <ShopsTab start={startOf("shops")} onOpenChat={openChat} onToSend={toSend} />
        ) : tab === "days" ? (
          <SentDaysTab start={startOf("days")} onOpenChat={openChat} onToSend={toSend} />
        ) : tab === "chats" ? (
          <ShopChatsTab start={start} onOpenChat={openChat} />
        ) : (
          <LinksTab />
        )}
      </div>
    </div>
  );
}

function LinksTab() {
  const [links, setLinks] = useState<ActivityLinks | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  useEffect(() => {
    let stale = false;
    const load = () =>
      activityLinks()
        .then((found) => {
          if (!stale) setLinks(found);
        })
        .catch((e: unknown) => {
          if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load the links.");
        });
    void load();
    const timer = window.setInterval(() => void load(), ACTIVITY_REFRESH_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, []);

  const toggle = (key: string) => setOpen((now) => (now === key ? null : key));

  if (error) {
    return (
      <p role="alert" className="activity-error">
        {error}
      </p>
    );
  }
  if (links === null) {
    return (
      <p className="invite-dialog-text" role="status">
        Getting the links...
      </p>
    );
  }
  return (
    <div className="activity-links">
      <div className="activity-table-scroll">
        <table className="activity-table" aria-label="Sign-up links">
          <thead>
            <tr>
              <th>Kind</th>
              <th>Email</th>
              <th>Made</th>
              <th>Opens</th>
              <th>Last opened</th>
              <th>Accounts made</th>
            </tr>
          </thead>
          {links.sign_up_links.map((link, index) => {
            const key = `link ${index}`;
            return (
              <tbody key={key}>
                <tr className="activity-table-row" onClick={() => toggle(key)}>
                  <td>
                    <button
                      type="button"
                      className="activity-unfold tap-area"
                      aria-expanded={open === key}
                      onClick={(event) => {
                        event.stopPropagation();
                        toggle(key);
                      }}
                    >
                      {link.kind}
                    </button>
                    {!link.working && <span className="activity-quiet"> (stopped)</span>}
                  </td>
                  <td>{link.email ?? ""}</td>
                  <td>
                    <When at={link.made_at} />
                  </td>
                  <td>{link.opens}</td>
                  <td>{link.last_opened_at && <When at={link.last_opened_at} />}</td>
                  <td>{link.accounts_made}</td>
                </tr>
                {open === key && (
                  <tr className="activity-unfolded">
                    <td colSpan={6}>
                      {link.opened.length === 0 ? (
                        "Never opened."
                      ) : (
                        <ul>
                          {link.opened.map((one, at) => (
                            <li key={at}>
                              <When at={one.at} /> · {one.device} · {one.browser}
                            </li>
                          ))}
                        </ul>
                      )}
                    </td>
                  </tr>
                )}
              </tbody>
            );
          })}
        </table>
      </div>
    </div>
  );
}
