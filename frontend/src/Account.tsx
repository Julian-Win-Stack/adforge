import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  ApiError,
  ConfirmFirst,
  InviteExpired,
  LinkExpired,
  acceptInvite,
  askPasswordReset,
  confirmEmail,
  makeInvite,
  newSignUpLink,
  newOnePersonLink,
  readInvite,
  readPasswordReset,
  readSignUpLink,
  resendConfirm,
  resetPassword,
  signIn,
  type Account,
  type InviteLink,
  type PasswordLink,
} from "./api";
import { MIN_PASSWORD } from "./password";
import { CloseIcon, SparkIcon } from "./icons";

const EXPIRED = "This invite link has expired or was already used. Ask for a new one.";
const LINK_EXPIRED_SIGN_IN = "This link has expired. Sign in to get a new one.";
const RESET_EXPIRED = "This link has expired. Ask for a new one.";

function said(error: unknown): string {
  return error instanceof ApiError ? error.message : "Couldn't reach the server. Try again.";
}

/** The page around the sign-in and invite forms: the logo and a card on the chat's warm
 * light, nothing else of the app. */
export function Gate({ children, area }: { children: ReactNode; area?: string }) {
  return (
    <main className="gate" data-area={area}>
      <div className="gate-card">
        <span className="brand-mark gate-mark" aria-hidden>
          <SparkIcon size={18} />
        </span>
        {children}
      </div>
    </main>
  );
}

/** Mails `email` a fresh confirm link. The server sends at most one a minute and never
 * says whether the account exists, so a press always reads as sent. */
function SendAgain({ email }: { email: string }) {
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  async function send() {
    if (sending) return;
    setSending(true);
    setError(null);
    setSent(false);
    try {
      await resendConfirm(email);
      setSent(true);
    } catch (e) {
      setError(said(e));
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="gate-again">
      <button type="button" className="text-button" disabled={sending} onClick={() => void send()}>
        Send again
      </button>
      {sent && (
        <p role="status" className="gate-hint">
          Sent. It can take a minute to arrive.
        </p>
      )}
      {error && (
        <p role="alert" className="gate-error">
          {error}
        </p>
      )}
    </div>
  );
}

/** After signing up through the shared link: nothing opens until the emailed link is
 * clicked. */
function CheckYourEmail({ email }: { email: string }) {
  return (
    <>
      <p className="gate-lead" role="status">
        Check your email. We sent a link to {email}.
      </p>
      <SendAgain email={email} />
    </>
  );
}

/** Forgot password: an Email box that mails a reset link. The answer is the same whether
 * the email has an account or not. */
function ForgotPassword({ typed, onBack }: { typed: string; onBack: () => void }) {
  const [email, setEmail] = useState(typed);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (sending) return;
    setSending(true);
    setError(null);
    try {
      await askPasswordReset(email.trim());
      setDone(true);
    } catch (e) {
      setError(said(e));
    } finally {
      setSending(false);
    }
  }

  return (
    <>
      <h1 className="gate-title">Forgot your password?</h1>
      {done ? (
        <p className="gate-lead" role="status">
          If that email has an account, we sent a reset link.
        </p>
      ) : (
        <>
          <p className="gate-lead">We'll email you a link to choose a new one.</p>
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
            <button type="submit" className="gate-button" disabled={sending}>
              Send reset link
            </button>
            {error && (
              <p role="alert" className="gate-error">
                {error}
              </p>
            )}
          </form>
        </>
      )}
      <button type="button" className="gate-link gate-note" onClick={onBack}>
        Back to sign in
      </button>
    </>
  );
}

/** The only page a signed-out person sees. Accounts come by invite or the shared sign-up
 * link, never from here; a forgotten password is reset by email from here. */
export function SignInPage({ onSignedIn }: { onSignedIn: (account: Account) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  // The account still to confirm, after signing in to it said so.
  const [toConfirm, setToConfirm] = useState<string | null>(null);
  const [forgot, setForgot] = useState(false);
  const [sending, setSending] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (sending) return;
    setSending(true);
    setError(null);
    setToConfirm(null);
    try {
      onSignedIn(await signIn(email.trim(), password));
    } catch (e) {
      setError(said(e));
      if (e instanceof ConfirmFirst) setToConfirm(e.email);
      setSending(false);
    }
  }

  if (forgot) {
    return (
      <Gate area="Sign-in page">
        <ForgotPassword typed={email.trim()} onBack={() => setForgot(false)} />
      </Gate>
    );
  }

  return (
    <Gate area="Sign-in page">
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
        {toConfirm !== null && <SendAgain email={toConfirm} />}
      </form>
      <button type="button" className="gate-link gate-note" onClick={() => setForgot(true)}>
        Forgot your password?
      </button>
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
  // Signed up through the shared link: the email to confirm before anything opens.
  const [checkEmail, setCheckEmail] = useState<string | null>(null);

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
      const answer = await acceptInvite(token, password, typed);
      if ("checkEmail" in answer) {
        setCheckEmail(answer.checkEmail);
        setSending(false);
      } else onSignedIn(answer);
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
    <Gate area="Invite page">
      <h1 className="gate-title">Welcome to AdForge</h1>
      {checkEmail !== null ? (
        <CheckYourEmail email={checkEmail} />
      ) : opened === undefined ? (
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

// A confirm link is opened once, even when React runs the page's effect twice in
// development: the second open would find the email already confirmed.
const confirming = new Map<string, Promise<Account>>();

/** Opened from the confirm link we email: confirms the email, signs the person in and opens
 * the app. */
export function ConfirmPage({
  token,
  onSignedIn,
}: {
  token: string;
  onSignedIn: (account: Account) => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const signedIn = useRef(onSignedIn);
  useEffect(() => {
    signedIn.current = onSignedIn;
  });

  useEffect(() => {
    let stale = false;
    let opening = confirming.get(token);
    if (opening === undefined) {
      opening = confirmEmail(token);
      confirming.set(token, opening);
    }
    opening
      .then((account) => {
        if (!stale) signedIn.current(account);
      })
      .catch((e: unknown) => {
        if (!stale) setError(e instanceof LinkExpired ? LINK_EXPIRED_SIGN_IN : said(e));
      });
    return () => {
      stale = true;
    };
  }, [token]);

  return (
    <Gate area="Confirm email page">
      <h1 className="gate-title">Welcome to AdForge</h1>
      {error === null ? (
        <p className="gate-lead" role="status">
          Confirming your email...
        </p>
      ) : (
        <>
          <p className="gate-lead" role="alert">
            {error}
          </p>
          <a className="gate-link gate-note" href="/">
            Sign in
          </a>
        </>
      )}
    </Gate>
  );
}

/** Opened from the reset link we email: choose a new password, then the app opens. */
export function ResetPage({
  uid,
  token,
  onSignedIn,
}: {
  uid: string;
  token: string;
  onSignedIn: (account: Account) => void;
}) {
  // undefined while asking, null for a link that no longer works.
  const [link, setLink] = useState<PasswordLink | null | undefined>(undefined);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  useEffect(() => {
    let stale = false;
    readPasswordReset(uid, token)
      .then((found) => {
        if (!stale) setLink(found);
      })
      .catch((e: unknown) => {
        if (stale) return;
        setLink(null);
        setError(said(e));
      });
    return () => {
      stale = true;
    };
  }, [uid, token]);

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
      onSignedIn(await resetPassword(uid, token, password));
    } catch (e) {
      if (e instanceof LinkExpired) setLink(null);
      else setError(said(e));
      setSending(false);
    }
  }

  return (
    <Gate area="New password page">
      <h1 className="gate-title">{link?.first ? "Set a password" : "New password"}</h1>
      {link === undefined ? (
        <p className="gate-lead" role="status">
          Opening your link...
        </p>
      ) : link === null ? (
        <>
          <p className="gate-lead" role="alert">
            {error ?? RESET_EXPIRED}
          </p>
          <a className="gate-link gate-note" href="/">
            Back to sign in
          </a>
        </>
      ) : (
        <>
          <p className="gate-lead">
            Choose a {link.first ? "" : "new "}password for {link.email}.
          </p>
          <form className="gate-form" onSubmit={submit}>
            {/* For password managers: the account the new password is for. */}
            <input
              type="email"
              autoComplete="username"
              value={link.email}
              readOnly
              hidden
              aria-hidden
            />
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
              Save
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

/** A link to copy by hand: staff send these themselves. */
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
  const [onePerson, setOnePerson] = useState<string | null>(null);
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

  async function makeOnePerson() {
    if (sending) return;
    setSending(true);
    setError(null);
    try {
      setOnePerson(await newOnePersonLink());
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
        aria-label="Invite or reset password"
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
          <h2>Invite or reset password</h2>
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
          <h3>Link for one person</h3>
          <div className="gate-form">
            <p className="invite-dialog-text">Works for one person, once, for 14 days.</p>
            {onePerson !== null && <LinkRow label="One-person link" link={onePerson} />}
            <button
              type="button"
              className={onePerson === null ? "text-button primary" : "text-button"}
              disabled={sending}
              onClick={() => void makeOnePerson()}
            >
              Make link
            </button>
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
