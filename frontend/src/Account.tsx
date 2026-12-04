import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  ApiError,
  InviteExpired,
  acceptInvite,
  makeInvite,
  readInvite,
  signIn,
  type Account,
} from "./api";
import { CloseIcon, SparkIcon } from "./icons";

const EXPIRED = "This invite link has expired or was already used. Ask for a new one.";
const MIN_PASSWORD = 8;

function said(error: unknown): string {
  return error instanceof ApiError ? error.message : "Couldn't reach the server. Try again.";
}

/** The page around the sign-in and invite forms: the logo and a card on the chat's warm
 * light, nothing else of the app. */
function Gate({ children }: { children: ReactNode }) {
  return (
    <main className="gate">
      <div className="gate-card">
        <span className="brand-mark gate-mark" aria-hidden>
          <SparkIcon size={18} />
        </span>
        {children}
      </div>
    </main>
  );
}

/** The only page a signed-out person sees. There is no sign-up: accounts come by invite. */
export function SignInPage({ onSignedIn }: { onSignedIn: (account: Account) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (sending) return;
    setSending(true);
    setError(null);
    try {
      onSignedIn(await signIn(email.trim(), password));
    } catch (e) {
      setError(said(e));
      setSending(false);
    }
  }

  return (
    <Gate>
      <h1 className="gate-title">AdForge</h1>
      <p className="gate-lead">Turn your product page into a video ad.</p>
      <form className="gate-form" onSubmit={submit}>
        <label className="gate-field">
          <span>Email</span>
          <input
            type="email"
            autoComplete="username"
            required
            autoFocus
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </label>
        <label className="gate-field">
          <span>Password</span>
          <input
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
        </label>
        <button type="submit" className="gate-button" disabled={sending}>
          Sign in
        </button>
        {error && (
          <p role="alert" className="gate-error">
            {error}
          </p>
        )}
      </form>
      <p className="gate-note">Forgot your password? Ask for a new invite link.</p>
    </Gate>
  );
}

/** Opened from an invite link: the person chooses a password and is signed in. The same
 * link resets a forgotten password. */
export function InvitePage({
  token,
  onSignedIn,
}: {
  token: string;
  onSignedIn: (account: Account) => void;
}) {
  // undefined while asking, null when the link is no good.
  const [email, setEmail] = useState<string | null | undefined>(undefined);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  useEffect(() => {
    let stale = false;
    readInvite(token)
      .then((found) => {
        if (!stale) setEmail(found);
      })
      .catch((e: unknown) => {
        if (stale) return;
        setEmail(null);
        setError(said(e));
      });
    return () => {
      stale = true;
    };
  }, [token]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (sending) return;
    if (password.length < MIN_PASSWORD) {
      setError(`Use at least ${MIN_PASSWORD} characters.`);
      return;
    }
    setSending(true);
    setError(null);
    try {
      onSignedIn(await acceptInvite(token, password));
    } catch (e) {
      if (e instanceof InviteExpired) setEmail(null);
      else setError(said(e));
      setSending(false);
    }
  }

  return (
    <Gate>
      <h1 className="gate-title">Welcome to AdForge</h1>
      {email === undefined ? (
        <p className="gate-lead" role="status">
          Opening your invite...
        </p>
      ) : email === null ? (
        <p className="gate-lead" role="alert">
          {error ?? EXPIRED}
        </p>
      ) : (
        <>
          <p className="gate-lead">Choose a password for {email}.</p>
          <form className="gate-form" onSubmit={submit}>
            {/* For password managers: the account the new password is for. */}
            <input type="email" autoComplete="username" value={email} readOnly hidden aria-hidden />
            <label className="gate-field">
              <span>Password</span>
              <input
                type="password"
                autoComplete="new-password"
                required
                minLength={MIN_PASSWORD}
                autoFocus
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </label>
            <p className="gate-hint">At least {MIN_PASSWORD} characters.</p>
            <button type="submit" className="gate-button" disabled={sending}>
              Start
            </button>
            {error && (
              <p role="alert" className="gate-error">
                {error}
              </p>
            )}
          </form>
        </>
      )}
    </Gate>
  );
}

/** Staff only: makes an invite link for an email, to copy and send by hand. The app sends
 * no emails. */
export function InviteDialog({ onClose }: { onClose: () => void }) {
  const [email, setEmail] = useState("");
  const [link, setLink] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const dialog = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    return () => before?.focus();
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (sending) return;
    setSending(true);
    setError(null);
    try {
      setLink(await makeInvite(email.trim()));
    } catch (e) {
      setError(said(e));
    } finally {
      setSending(false);
    }
  }

  async function copy() {
    if (link === null) return;
    try {
      await navigator.clipboard.writeText(link);
      setCopied(true);
    } catch {
      setError("Couldn't copy. Select the link and copy it yourself.");
    }
  }

  return (
    <div className="dialog-backdrop" onMouseDown={onClose}>
      <div
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-label="Invite someone"
        className="invite-dialog"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            onClose();
          }
        }}
      >
        <div className="invite-dialog-head">
          <h2>Invite someone</h2>
          <button type="button" className="icon-button" aria-label="Close" onClick={onClose}>
            <CloseIcon size={14} />
          </button>
        </div>
        {link === null ? (
          <form className="gate-form" onSubmit={submit}>
            <p className="invite-dialog-text">
              They get a link to choose a password. It works once, for 14 days.
            </p>
            <label className="gate-field">
              <span>Email</span>
              <input
                type="email"
                required
                autoFocus
                value={email}
                onChange={(event) => setEmail(event.target.value)}
              />
            </label>
            <button type="submit" className="gate-button" disabled={sending}>
              Make link
            </button>
          </form>
        ) : (
          <div className="gate-form">
            <p className="invite-dialog-text">Send this link to {email.trim()} yourself.</p>
            <div className="invite-link-row">
              <input
                aria-label="Invite link"
                readOnly
                value={link}
                onFocus={(event) => event.currentTarget.select()}
              />
              <button type="button" className="text-button primary" onClick={() => void copy()}>
                {copied ? "Copied" : "Copy"}
              </button>
            </div>
          </div>
        )}
        {error && (
          <p role="alert" className="gate-error">
            {error}
          </p>
        )}
      </div>
    </div>
  );
}
