import { useState, type ReactNode } from "react";
import type { ActivityLink } from "./Activity";
import { PersonTimeline } from "./PersonTimeline";
import { ShopPanel } from "./ShopPanel";

/** Which shop is open beside one of Activity's lists, and which account's timeline stands in
 * its place, at the moment it opens on. */
export function useOpenShop(start: ActivityLink) {
  const [picked, setPicked] = useState<string | null>(
    start.shop ?? (start.person === null ? null : `account:${start.person}`),
  );
  const [timeline, setTimeline] = useState<{ account: number; at?: string } | null>(
    start.person === null ? null : { account: start.person },
  );
  return {
    picked,
    timeline,
    setTimeline,
    pick: (key: string | null) => {
      setPicked(key);
      setTimeline(null);
    },
  };
}

/** A list of Activity's with the shop picked in it beside it; on a narrow screen the shop
 * takes the list's place. */
export function ListWithShop({
  open,
  name,
  back,
  at,
  onBack,
  onOpenChat,
  onToSend,
  onChanged,
  children,
}: {
  open: ReturnType<typeof useOpenShop>;
  /** The open shop's name. */
  name: string;
  /** What the way back to the list says. */
  back: string;
  /** Where the list stands, for the way back from a chat. */
  at: Pick<ActivityLink, "tab" | "day">;
  onBack: () => void;
  onOpenChat: (sessionId: string, at: ActivityLink) => void;
  onToSend: () => void;
  /** Something in the open shop changes the list too. */
  onChanged: () => void;
  children: ReactNode;
}) {
  const { picked, timeline, setTimeline } = open;
  const openChat = (sessionId: string) =>
    onOpenChat(sessionId, { ...at, person: timeline?.account ?? null, shop: picked });
  return (
    <div
      className="activity-body"
      data-picked={picked !== null || undefined}
      data-timeline={timeline !== null || undefined}
    >
      <div className="activity-people">{children}</div>
      {timeline !== null ? (
        <PersonTimeline
          key={timeline.account}
          id={timeline.account}
          at={timeline.at}
          back={`Back to ${name}`}
          onBack={() => setTimeline(null)}
          onOpenChat={openChat}
        />
      ) : (
        picked !== null && (
          <ShopPanel
            key={picked}
            shopKey={picked}
            back={back}
            onBack={onBack}
            onOpenChat={openChat}
            onOpenTimeline={(account, moment) => setTimeline({ account, at: moment })}
            onToSend={onToSend}
            onChanged={onChanged}
          />
        )
      )}
    </div>
  );
}
