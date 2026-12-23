import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { fullTime } from "./activityParts";
import { ApiError } from "./api";
import { CloseIcon } from "./icons";
import {
  connectGmail,
  listConnections,
  removeGmail,
  type Connections,
  type GmailConnection,
  type InstantlyConnection,
} from "./outreachApi";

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

  // Only the newest question's answer is shown: an older one may come later, and know nothing
  // of an account just connected or removed.
  const newest = useRef(0);
  const load = useCallback(() => {
    const mine = ++newest.current;
    return listConnections()
      .then((answer) => {
        if (mine !== newest.current) return;
        setFound(answer);
        setError(null);
        setNow(Date.now());
      })
      .catch((e: unknown) => {
        if (mine === newest.current) setError(saidWhy(e, "Couldn't load Connections."));
      });
  }, []);

  useEffect(() => {
    void load();
    const asking = window.setInterval(() => void load(), CONNECTIONS_REFRESH_MS);
    const counting = window.setInterval(() => setNow(Date.now()), 1_000);
    return () => {
      newest.current += 1;
      window.clearInterval(asking);
      window.clearInterval(counting);
    };
  }, [load]);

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
        {instantly && (
          <section className="connections-kind" aria-labelledby="connections-instantly">
            <h3 id="connections-instantly">Instantly</h3>
            <ul>
              <MailboxRow name="Instantly" connected={instantly.connected}>
                <p>{instantly.connected ? whatItSees(instantly) : instantly.problem}</p>
                {(instantly.last_checked_at || instantly.threads > 0) && (
                  <CheckedLine mailbox={instantly} now={now} />
                )}
              </MailboxRow>
            </ul>
          </section>
        )}
        {found && (
          <section className="connections-kind" aria-labelledby="connections-gmail">
            <h3 id="connections-gmail">Gmail</h3>
            {found.gmail.length > 0 && (
              <ul>
                {found.gmail.map((account) => (
                  <GmailRow
                    key={account.id}
                    account={account}
                    now={now}
                    onRemoved={async () => {
                      await load();
                      // Its button is gone with it: Escape and Tab go on from the dialog.
                      dialog.current?.focus();
                    }}
                  />
                ))}
              </ul>
            )}
            <GmailForm onConnected={load} />
          </section>
        )}
        {!found && !error && (
          <p className="connections-wait" role="status">
            Checking the connections...
          </p>
        )}
      </div>
    </div>
  );
}

const saidWhy = (e: unknown, otherwise: string) => (e instanceof ApiError ? e.message : otherwise);

/** "Last checked 4 seconds ago · 14 outreach threads". */
function CheckedLine({
  mailbox: { last_checked_at: at, threads },
  now,
}: {
  mailbox: Pick<GmailConnection, "last_checked_at" | "threads">;
  now: number;
}) {
  return (
    <p>
      {at && (
        <time dateTime={at} title={fullTime(at)}>
          {lastChecked(at, now)}
        </time>
      )}
      {at && " · "}
      {counted(threads, "outreach thread")}
    </p>
  );
}

/** One Gmail account. Remove asks once more in place: connecting the account again takes a
 * new app password from Google. */
function GmailRow({
  account,
  now,
  onRemoved,
}: {
  account: GmailConnection;
  now: number;
  onRemoved: () => Promise<void>;
}) {
  const [asking, setAsking] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const remove = async () => {
    setRemoving(true);
    setError(null);
    try {
      await removeGmail(account.id);
      await onRemoved();
    } catch (e) {
      setError(saidWhy(e, "Couldn't remove it. Try again."));
    }
    setRemoving(false);
  };

  return (
    <MailboxRow
      name={account.address}
      connected={account.connected}
      action={
        asking ? (
          <>
            <button
              type="button"
              className="text-button tap-area"
              disabled={removing}
              onClick={() => setAsking(false)}
            >
              Keep
            </button>
            <button
              type="button"
              className="text-button danger tap-area"
              autoFocus
              disabled={removing}
              onClick={() => void remove()}
            >
              {removing ? "Removing..." : "Remove it"}
            </button>
          </>
        ) : (
          <button
            type="button"
            className="text-button connections-remove tap-area"
            aria-label={`Remove ${account.address}`}
            onClick={() => setAsking(true)}
          >
            Remove
          </button>
        )
      }
    >
      {account.problem && <p>{account.problem}</p>}
      {account.connected && !account.last_checked_at ? (
        <p>
          Reading its outreach threads for the first time
          {account.threads > 0 && ` · ${account.threads} so far`}
        </p>
      ) : (
        <CheckedLine mailbox={account} now={now} />
      )}
      {error && (
        <p role="alert" className="connections-error">
          {error}
        </p>
      )}
    </MailboxRow>
  );
}

/** The box that connects a Gmail account. A refused one keeps what was typed. */
function GmailForm({ onConnected }: { onConnected: () => Promise<void> }) {
  const [address, setAddress] = useState("");
  const [password, setPassword] = useState("");
  const [connecting, setConnecting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const connect = async (event: FormEvent) => {
    event.preventDefault();
    if (connecting) return;
    setConnecting(true);
    setError(null);
    try {
      await connectGmail(address, password);
      setAddress("");
      setPassword("");
      await onConnected();
    } catch (e) {
      setError(saidWhy(e, "Couldn't connect it. Try again."));
    }
    setConnecting(false);
  };

  return (
    <form className="connections-new" onSubmit={(event) => void connect(event)}>
      <label className="gate-field">
        Gmail address
        <input
          type="email"
          autoComplete="off"
          required
          value={address}
          onChange={(event) => setAddress(event.target.value)}
        />
      </label>
      <label className="gate-field">
        App password (16 letters)
        {/* "new-password": the browser must not fill in the account's normal one. */}
        <input
          type="password"
          autoComplete="new-password"
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
      </label>
      <button type="submit" className="text-button primary tap-area" disabled={connecting}>
        {connecting ? "Connecting..." : "Connect"}
      </button>
      {error && (
        <p role="alert" className="connections-error">
          {error}
        </p>
      )}
      <p className="connections-hint">
        Make an app password at{" "}
        <a href="https://myaccount.google.com/apppasswords" target="_blank" rel="noreferrer">
          myaccount.google.com/apppasswords
        </a>
        . AdForge only opens threads you started with a &ldquo;video ad&rdquo; email.
      </p>
    </form>
  );
}

/** One mailbox: its name, what is known of it in small lines, whether it works, and what can
 * be done with it. */
function MailboxRow({
  name,
  connected,
  action,
  children,
}: {
  name: string;
  connected: boolean;
  action?: ReactNode;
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
      {action && <div className="connections-actions">{action}</div>}
    </li>
  );
}
