import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import {
  ApiError,
  InviteExpired,
  acceptInvite,
  makeInvite,
  newSignUpLink,
  readInvite,
  readSignUpLink,
  signIn,
  type Account,
  type InviteLink,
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

/** The only page a signed-out person sees. Accounts come by invite or the shared sign-up
 * link, never from here. */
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

/** Opened from an invite link. The shared sign-up link asks for the person's own email and
 * a password and makes their account; an emailed link lets that person choose a password,
 * which also resets a forgotten one. Either signs the person in. */
export function InvitePage({
  token,
  onSignedIn,
}: {
  token: string;
  onSignedIn: (account: Account) => void;
}) {
  // undefined while asking.
  const [opened, setOpened] = useState<InviteLink | undefined>(undefined);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  useEffect(() => {
    let stale = false;
    readInvite(token)
      .then((found) => {
        if (!stale) setOpened(found);
      })
      .catch((e: unknown) => {
        if (stale) return;
        setOpened({ kind: "dead" });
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
      const typed = opened?.kind === "sign-up" ? email.trim() : undefined;
      onSignedIn(await acceptInvite(token, password, typed));
    } catch (e) {
      if (e instanceof InviteExpired) setOpened({ kind: "dead" });
      else setError(said(e));
      setSending(false);
    }
  }

  const passwordBox = (
    <>
      <label className="gate-field">
        <span>Password</span>
        <input
          type="password"
          autoComplete="new-password"
          required
          minLength={MIN_PASSWORD}
          autoFocus={opened?.kind === "emailed"}
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
      </label>
      <p className="gate-hint">At least {MIN_PASSWORD} characters.</p>
    </>
  );
  const errorLine = error && (
    <p role="alert" className="gate-error">
      {error}
    </p>
  );

  return (
    <Gate>
      <h1 className="gate-title">Welcome to AdForge</h1>
      {opened === undefined ? (
        <p className="gate-lead" role="status">
          Opening your invite...
        </p>
      ) : opened.kind === "dead" ? (
        <p className="gate-lead" role="alert">
          {error ?? EXPIRED}
        </p>
      ) : opened.kind === "sign-up" ? (
        <>
          <p className="gate-lead">Create your account.</p>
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
            {passwordBox}
            <button type="submit" className="gate-button" disabled={sending}>
              Create account
            </button>
            {errorLine}
          </form>
        </>
      ) : (
        <>
          <p className="gate-lead">Choose a password for {opened.email}.</p>
          <form className="gate-form" onSubmit={submit}>
            {/* For password managers: the account the new password is for. */}
            <input
              type="email"
              autoComplete="username"
              value={opened.email}
              readOnly
              hidden
              aria-hidden
            />
            {passwordBox}
            <button type="submit" className="gate-button" disabled={sending}>
              Start
            </button>
            {errorLine}
          </form>
        </>
      )}
    </Gate>
  );
}

/** A link to copy by hand: the app sends no emails. */
function LinkRow({ label, link }: { label: string; link: string }) {
  const [copied, setCopied] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function copy() {
    try {
      await navigator.clipboard.writeText(link);
      setCopied(link);
      setError(null);
    } catch {
      setError("Couldn't copy. Select the link and copy it yourself.");
    }
  }

  return (
    <>
      <div className="invite-link-row">
        <input
          aria-label={label}
          readOnly
          value={link}
          onFocus={(event) => event.currentTarget.select()}
        />
        <button type="button" className="text-button primary" onClick={() => void copy()}>
          {copied === link ? "Copied" : "Copy"}
        </button>
      </div>
      {error && (
        <p role="alert" className="gate-error">
          {error}
        </p>
      )}
    </>
  );
}

/** Staff only: the shared sign-up link to copy and send to anyone, a button that replaces
 * it, and a one-use link to reset someone's password. */
export function InviteDialog({ onClose }: { onClose: () => void }) {
  const [shared, setShared] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [reset, setReset] = useState<{ email: string; link: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    return () => before?.focus();
  }, []);

  useEffect(() => {
    let stale = false;
    readSignUpLink()
      .then((link) => {
        if (!stale) setShared(link);
      })
      .catch((e: unknown) => {
        if (!stale) setError(said(e));
      });
    return () => {
      stale = true;
    };
  }, []);

  async function replace() {
    if (sending) return;
    setSending(true);
    setError(null);
    try {
      setShared(await newSignUpLink());
    } catch (e) {
      setError(said(e));
    } finally {
      setSending(false);
    }
  }

  async function makeReset(event: FormEvent) {
    event.preventDefault();
    if (sending) return;
    setSending(true);
    setError(null);
    try {
      const typed = email.trim();
      setReset({ email: typed, link: await makeInvite(typed) });
    } catch (e) {
      setError(said(e));
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="dialog-backdrop" onMouseDown={onClose}>
      <div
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
        <div className="gate-form">
          <p className="invite-dialog-text">Anyone with this link can make an account.</p>
          {shared === null ? (
            <p className="invite-dialog-text" role="status">
              Getting the link...
            </p>
          ) : (
            <LinkRow label="Sign-up link" link={shared} />
          )}
          <div className="invite-dialog-renew">
            <button
              type="button"
              className="text-button"
              disabled={sending || shared === null}
              onClick={() => void replace()}
            >
              Make a new link
            </button>
            <span className="gate-hint">The old link stops working.</span>
          </div>
        </div>
        <div className="invite-dialog-part">
          <h3>Reset someone's password</h3>
          {reset === null ? (
            <form className="gate-form" onSubmit={makeReset}>
              <label className="gate-field">
                <span>Email</span>
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                />
              </label>
              <button type="submit" className="text-button primary" disabled={sending}>
                Make reset link
              </button>
            </form>
          ) : (
            <div className="gate-form">
              <p className="invite-dialog-text">
                Works once, for 14 days. Send it to {reset.email} yourself.
              </p>
              <LinkRow label="Reset link" link={reset.link} />
            </div>
          )}
        </div>
        {error && (
          <p role="alert" className="gate-error">
            {error}
          </p>
        )}
      </div>
    </div>
  );
}
