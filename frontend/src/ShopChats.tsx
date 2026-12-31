import { useEffect, useState } from "react";
import type { ActivityLink } from "./Activity";
import { ApiError } from "./api";
import {
  markOwnAccount,
  shopChatMessages,
  shopChats,
  type ShopChat,
  type ShopChatMessage,
} from "./activityApi";
import { ACTIVITY_REFRESH_MS, dayOrToday, exactTime, timeOfDay, When } from "./activityParts";
import { ChatLink } from "./ChatLink";
import { sessionTitle } from "./sessionTitle";
import { SwitchRow } from "./SwitchRow";

/** Staff's Chats: the shops' chats without staff's own, each with exactly when the shop last wrote
 * in it, and a press away from every message it sent. */
export function ShopChatsTab({
  start,
  onOpenChat,
}: {
  start: ActivityLink;
  onOpenChat: (sessionId: string, at: ActivityLink) => void;
}) {
  const [chats, setChats] = useState<ShopChat[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(start.chat ?? null);
  // Null until the fold is pressed: it starts open only on the way back to one of its chats.
  const [ownPressed, setOwnPressed] = useState<boolean | null>(null);
  // Counts up to ask again at once.
  const [asked, setAsked] = useState(0);

  useEffect(() => {
    let stale = false;
    const load = () =>
      shopChats()
        .then((found) => {
          if (stale) return;
          setChats(found);
          setError(null);
        })
        .catch((e: unknown) => {
          if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load the chats.");
        });
    void load();
    const timer = window.setInterval(() => void load(), ACTIVITY_REFRESH_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [asked]);

  const own = chats?.filter((one) => one.own) ?? [];
  const ownShown = ownPressed ?? own.some((one) => one.chat.id === start.chat);
  const table = (rows: ShopChat[], label: string) => (
    <ChatsTable
      label={label}
      chats={rows}
      open={open}
      onToggle={(id) => setOpen((now) => (now === id ? null : id))}
      onOpenChat={(id) => onOpenChat(id, { person: null, tab: "chats", chat: id })}
      onOwn={(chat) =>
        void markOwnAccount(chat.account, !chat.own)
          .then(() => setAsked((times) => times + 1))
          .catch((e: unknown) =>
            setError(e instanceof ApiError ? e.message : "Couldn't mark the account."),
          )
      }
    />
  );
  return (
    <div className="activity-links">
      {error && (
        <p role="alert" className="activity-error">
          {error}
        </p>
      )}
      {chats === null ? (
        !error && (
          <p className="invite-dialog-text" role="status">
            Getting the chats...
          </p>
        )
      ) : (
        <>
          {chats.length > own.length ? (
            table(
              chats.filter((one) => !one.own),
              "Shops' chats",
            )
          ) : (
            <p className="invite-dialog-text">No shop has a chat yet.</p>
          )}
          {own.length > 0 && (
            <>
              <button
                type="button"
                className="text-button shop-unfold tap-area"
                aria-expanded={ownShown}
                onClick={() => setOwnPressed(!ownShown)}
              >
                Yours · {own.length} {own.length === 1 ? "chat" : "chats"}
              </button>
              {ownShown && table(own, "Your chats")}
            </>
          )}
        </>
      )}
    </div>
  );
}

function ChatsTable({
  label,
  chats,
  open,
  onToggle,
  onOpenChat,
  onOwn,
}: {
  label: string;
  chats: ShopChat[];
  open: string | null;
  onToggle: (id: string) => void;
  onOpenChat: (id: string) => void;
  onOwn: (chat: ShopChat) => void;
}) {
  return (
    <table className="activity-table chats-table" aria-label={label}>
      <thead>
        <tr>
          <th>Shop</th>
          <th>Chat</th>
          <th>Last message from the shop</th>
          <th>Sent</th>
        </tr>
      </thead>
      {chats.map((one) => {
        const { id } = one.chat;
        return (
          <tbody key={id}>
            <tr className="activity-table-row" onClick={() => onToggle(id)}>
              <td>{one.email}</td>
              <td>
                <button
                  type="button"
                  className="activity-unfold tap-area"
                  aria-expanded={open === id}
                  onClick={(event) => {
                    event.stopPropagation();
                    onToggle(id);
                  }}
                >
                  {sessionTitle(one.chat, { staff: true })}
                </button>
                {one.chat.hidden && <span className="activity-quiet"> deleted by the shop</span>}
              </td>
              <td>
                {one.last_at ? (
                  <When
                    at={one.last_at}
                    words={`${dayOrToday(one.last_at)}, ${timeOfDay(one.last_at)}`}
                  />
                ) : (
                  "Nothing yet"
                )}
              </td>
              <td>
                {one.sent}
                <span className="chats-sent-word"> sent</span>
              </td>
            </tr>
            {open === id && (
              <tr className="activity-unfolded">
                <td colSpan={4}>
                  <Messages id={id} newest={one.last_at} />
                  {!one.chat.hidden && (
                    <ChatLink id={id} onOpen={onOpenChat}>
                      Open chat
                    </ChatLink>
                  )}
                  <SwitchRow
                    className="chats-own"
                    name="This account is mine"
                    about="All its chats move under “Yours” at the foot of this list. Nothing else changes."
                    on={one.own}
                    onFlip={() => onOwn(one)}
                  />
                </td>
              </tr>
            )}
          </tbody>
        );
      })}
    </table>
  );
}

/** All the shop wrote in one chat, oldest first; read again when `newest` moves. */
function Messages({ id, newest }: { id: string; newest: string | null }) {
  const [messages, setMessages] = useState<ShopChatMessage[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let stale = false;
    shopChatMessages(id)
      .then((found) => {
        if (stale) return;
        setMessages(found);
        setError(null);
      })
      .catch((e: unknown) => {
        if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load its messages.");
      });
    return () => {
      stale = true;
    };
  }, [id, newest]);

  if (error) {
    return (
      <p role="alert" className="activity-error">
        {error}
      </p>
    );
  }
  if (messages === null) {
    return (
      <p className="activity-quiet" role="status">
        Getting its messages...
      </p>
    );
  }
  if (messages.length === 0) return <p className="activity-quiet">The shop sent nothing in it.</p>;
  return (
    <ol className="story-rows chats-messages" aria-label="Messages">
      {messages.map((one) => (
        <li key={one.id} className="story-row" data-who={one.by_staff ? "staff" : "shop"}>
          <When at={one.at} words={exactTime(one.at)} />
          <span className="story-row-words">
            {one.what}
            {one.text && (
              <>
                : <span className="story-said">“{one.text}”</span>
              </>
            )}
          </span>
        </li>
      ))}
    </ol>
  );
}
