import { useEffect, useRef, useState, type ReactNode } from "react";
import { fullTime } from "./Activity";
import { ApiError } from "./api";
import { CloseIcon } from "./icons";
import { listConnections, type Connections, type InstantlyConnection } from "./outreachApi";

export function connectionsInPath(): boolean {
  return /^\/connections\/?$/.test(window.location.pathname);
}

// AdForge looks for new replies every 30 seconds; the open page asks a little more often, so
// "Last checked" stays true.
export const CONNECTIONS_REFRESH_MS = 15_000;

const counted = (count: number, one: string) => `${count} ${one}${count === 1 ? "" : "s"}`;

/** "Last checked 4 seconds ago", in one whole unit. */
export function lastChecked(at: string, now: number = Date.now()): string {
  const seconds = Math.max(0, Math.floor((now - new Date(at).getTime()) / 1000));
  if (seconds < 1) return "Last checked just now";
  const [length, unit] =
    seconds < 60
      ? [seconds, "second"]
      : seconds < 3_600
        ? [Math.floor(seconds / 60), "minute"]
        : seconds < 86_400
          ? [Math.floor(seconds / 3_600), "hour"]
          : [Math.floor(seconds / 86_400), "day"];
  return `Last checked ${counted(Number(length), String(unit))} ago`;
}

/** What Instantly's key sees: `30 inboxes · campaign “Pre-warmed”`. */
export function whatItSees({ inboxes, campaigns }: InstantlyConnection): string {
  const names = campaigns.map((name) => `“${name}”`).join(", ");
  const which =
    campaigns.length === 0
      ? "no campaign"
      : `${campaigns.length === 1 ? "campaign" : "campaigns"} ${names}`;
  return `${inboxes} ${inboxes === 1 ? "inbox" : "inboxes"} · ${which}`;
}

/** Staff only (spec #2012): the mailboxes AdForge reads shops' replies in and answers from. */
export function ConnectionsDialog({ onClose }: { onClose: () => void }) {
  const [found, setFound] = useState<Connections | null>(null);
  const [error, setError] = useState<string | null>(null);
  const dialog = useRef<HTMLDivElement>(null);
  // Counts the "seconds ago" up between answers.
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    dialog.current?.focus();
    return () => before?.focus();
  }, []);

  useEffect(() => {
    let stale = false;
    const load = () =>
      listConnections()
        .then((answer) => {
          if (stale) return;
          setFound(answer);
          setError(null);
          setNow(Date.now());
        })
        .catch((e: unknown) => {
          if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load Connections.");
        });
    void load();
    const asking = window.setInterval(() => void load(), CONNECTIONS_REFRESH_MS);
    const counting = window.setInterval(() => setNow(Date.now()), 1_000);
    return () => {
      stale = true;
      window.clearInterval(asking);
      window.clearInterval(counting);
    };
  }, []);

  const instantly = found?.instantly;
  return (
    <div className="dialog-backdrop" onMouseDown={onClose}>
      <div
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-label="Connections"
        tabIndex={-1}
        className="invite-dialog connections-dialog"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            onClose();
          }
        }}
      >
        <div className="invite-dialog-head">
          <h2>Connections</h2>
          <button
            type="button"
            className="icon-button tap-area"
            aria-label="Close"
            onClick={onClose}
          >
            <CloseIcon size={14} />
          </button>
        </div>
        <p className="invite-dialog-text">
          Where AdForge reads shops&rsquo; replies and answers them.
        </p>
        {error && (
          <p role="alert" className="connections-error">
            {error}
          </p>
        )}
        {instantly ? (
          <section className="connections-kind" aria-labelledby="connections-instantly">
            <h3 id="connections-instantly">Instantly</h3>
            <ul>
              <MailboxRow name="Instantly" connected={instantly.connected}>
                <p>{instantly.connected ? whatItSees(instantly) : instantly.problem}</p>
                {(instantly.last_checked_at || instantly.threads > 0) && (
                  <p>
                    {instantly.last_checked_at && (
                      <time
                        dateTime={instantly.last_checked_at}
                        title={fullTime(instantly.last_checked_at)}
                      >
                        {lastChecked(instantly.last_checked_at, now)}
                      </time>
                    )}
                    {instantly.last_checked_at && " · "}
                    {counted(instantly.threads, "outreach thread")}
                  </p>
                )}
              </MailboxRow>
            </ul>
          </section>
        ) : (
          !error && (
            <p className="connections-wait" role="status">
              Checking the connections...
            </p>
          )
        )}
      </div>
    </div>
  );
}

/** One mailbox: its name, what is known of it in small lines, and whether it works. */
function MailboxRow({
  name,
  connected,
  children,
}: {
  name: string;
  connected: boolean;
  children: ReactNode;
}) {
  return (
    <li className="connections-row">
      <div className="connections-facts">
        <p className="connections-name">{name}</p>
        {children}
      </div>
      <span className="connections-state" data-connected={connected || undefined}>
        <span className="connections-dot" aria-hidden="true" />
        {connected ? "Connected" : "Not connected"}
      </span>
    </li>
  );
}
