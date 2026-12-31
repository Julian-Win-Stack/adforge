import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import type { ActivityLink } from "./Activity";
import { ApiError } from "./api";
import { inTheApp, type CameLine, type CameShop, type InTheApp } from "./activityApi";
import { ACTIVITY_REFRESH_MS } from "./activityParts";
import { ListWithShop, useOpenShop } from "./OpenShop";

/** Staff's In the app: every shop with an account, the last day it really came and what it did
 * then, whoever came last on top. */
export function InTheAppTab({
  start,
  onOpenChat,
  onToSend,
}: {
  /** The shop to open on. */
  start: ActivityLink;
  onOpenChat: (sessionId: string, at: ActivityLink) => void;
  onToSend: () => void;
}) {
  const [found, setFound] = useState<InTheApp | null>(null);
  const [error, setError] = useState<string | null>(null);
  const open = useOpenShop(start);
  const pickedButton = useRef<HTMLButtonElement>(null);
  const [asked, setAsked] = useState(0);

  useEffect(() => {
    let stale = false;
    const load = () =>
      inTheApp()
        .then((shops) => {
          if (stale) return;
          setFound(shops);
          setError(null);
        })
        .catch((e: unknown) => {
          if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load the shops.");
        });
    void load();
    const timer = window.setInterval(() => void load(), ACTIVITY_REFRESH_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [asked]);

  const picked = [...(found?.shops ?? []), ...(found?.never_started ?? [])].find(
    (one) => one.key === open.picked,
  );
  const picking = { picked: open.picked, pickedButton, onPick: open.pick };

  function goBack() {
    // On a narrow screen the list was away: back to the row that was pressed.
    const button = pickedButton.current;
    open.pick(null);
    requestAnimationFrame(() => button?.focus());
  }

  return (
    <>
      {error && (
        <p role="alert" className="activity-error">
          {error}
        </p>
      )}
      <ListWithShop
        open={open}
        name={picked?.name ?? "the shop"}
        back="Back to In the app"
        at={{ tab: "app" }}
        onBack={goBack}
        onOpenChat={onOpenChat}
        onToSend={onToSend}
        onChanged={() => setAsked((times) => times + 1)}
      >
        {found === null ? (
          !error && (
            <p className="invite-dialog-text" role="status">
              Getting the shops...
            </p>
          )
        ) : (
          <>
            <Lead counts={found.counts} />
            {found.shops.length > 0 && (
              <>
                <div className="came-heads" aria-hidden="true">
                  <span>Shop</span>
                  <span>Ads · how far</span>
                  <span>The last day it came, and what it did</span>
                </div>
                <ul className="came-list" aria-label="Shops in the app">
                  {found.shops.map((shop) => (
                    <Shop key={shop.key} shop={shop} {...picking} />
                  ))}
                </ul>
              </>
            )}
            <NeverStarted shops={found.never_started} {...picking} />
            <Yours accounts={found.own} />
            <p className="came-note">
              A real visit: the shop did something, or had the app on its screen for 30 seconds or
              more. A quick look is shorter, with nothing pressed (a tab that reloads, a back
              button). Press a shop to see everything it did.
            </p>
          </>
        )}
      </ListWithShop>
    </>
  );
}

type Picking = {
  /** The key of the shop that is open. */
  picked: string | null;
  pickedButton: RefObject<HTMLButtonElement | null>;
  onPick: (key: string) => void;
};

function Lead({ counts }: { counts: InTheApp["counts"] }) {
  const many = (count: number) => (count === 0 ? "none" : count);
  return (
    <p className="days-lead">
      <strong>
        {counts.shops === 1 ? "1 shop has an account." : `${counts.shops} shops have an account.`}
      </strong>{" "}
      {many(counts.finished)} finished an ad · {many(counts.tapped)} tapped the card button ·{" "}
      {many(counts.saved)} saved a card · {many(counts.today)} came today. Newest first. Pacific
      time. Your own looks are left out.
    </p>
  );
}

/** The shop's name, a press on which, or anywhere on its row, opens the shop. */
function Name({
  shop,
  picked,
  pickedButton,
  onPick,
}: { shop: { key: string; name: string } } & Picking) {
  const isPicked = picked === shop.key;
  return (
    <button
      type="button"
      ref={isPicked ? pickedButton : undefined}
      className="came-press activity-shop-name"
      aria-label={`Open ${shop.name}`}
      aria-current={isPicked || undefined}
      onClick={() => onPick(shop.key)}
    >
      {shop.name}
    </button>
  );
}

function Shop({ shop, ...picking }: { shop: CameShop } & Picking) {
  const { finished_ads: ads, how_far: far } = shop;
  return (
    <li className="came-row" data-picked={picking.picked === shop.key || undefined}>
      <div className="came-who">
        <Name shop={shop} {...picking} />
        {shop.email && <span className="came-quiet">{shop.email}</span>}
      </div>
      <p className="came-far">
        <span className="came-count" data-zero={ads === 0 || undefined}>
          <strong>{ads}</strong> {ads === 1 ? "ad" : "ads"}
        </span>{" "}
        {far.words && (
          <strong className="came-step" data-money={far.money || undefined}>
            {far.words}
          </strong>
        )}
      </p>
      <div className="came-did">
        {shop.on_now_since === null ? (
          <strong className="came-day">{shop.day}</strong>
        ) : (
          <span className="activity-on-now came-day">
            <span className="activity-on-now-dot" aria-hidden="true" />
            On now · since {shop.on_now_since}
          </span>
        )}
        {shop.lines.length > 0 && (
          <ul className="came-lines">
            {shop.lines.map((line, index) => (
              <Line key={index} line={line} />
            ))}
          </ul>
        )}
        {shop.more > 0 && <p className="came-quiet">+{shop.more} more that day</p>}
        {shop.visits && <p className="came-quiet">{shop.visits}</p>}
        {shop.warnings.map((words) => (
          <p key={words} className="shops-warn">
            {words}
          </p>
        ))}
      </div>
    </li>
  );
}

function Line({ line }: { line: CameLine }) {
  const video = line.kind === "video";
  return (
    <li className="came-line" data-kind={line.kind}>
      <span className="came-at">{line.at}</span>{" "}
      <span className="came-tag" data-tone={video ? "blue" : undefined}>
        {line.tag}
      </span>{" "}
      <span className="came-words">{line.words}</span>
    </li>
  );
}

/** A group under the list, folded until its head is pressed. */
function Folded({ name, facts, children }: { name: string; facts: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <section className="came-fold" aria-label={name}>
      <button
        type="button"
        className="came-fold-head"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <span className="days-caret" aria-hidden="true">
          {open ? "▾" : "▸"}
        </span>
        <span>
          <strong>{name}</strong> · {facts}
        </span>
      </button>
      {open && children}
    </section>
  );
}

function NeverStarted({ shops, ...picking }: { shops: InTheApp["never_started"] } & Picking) {
  if (shops.length === 0) return null;
  return (
    <Folded
      name={`Opened their own link, never started · ${shops.length}`}
      facts={`newest: ${shops[0].opened}`}
    >
      <ul>
        {shops.map((shop) => (
          <li
            key={shop.key}
            className="came-small"
            data-picked={picking.picked === shop.key || undefined}
          >
            <Name shop={shop} {...picking} />
            <span className="came-quiet">{shop.email}</span>
            <span className="came-quiet">opened {shop.opened}</span>
          </li>
        ))}
      </ul>
    </Folded>
  );
}

function Yours({ accounts }: { accounts: InTheApp["own"] }) {
  if (accounts.length === 0) return null;
  return (
    <Folded name={`Yours · ${accounts.length}`} facts={accounts.map((one) => one.email).join(", ")}>
      <ul>
        {accounts.map((one) => (
          <li key={one.account} className="came-small">
            <span>{one.email}</span>
            <span className="came-quiet" />
            <span className="came-quiet">{one.last_seen}</span>
          </li>
        ))}
      </ul>
    </Folded>
  );
}
