import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, mailPasswordLink, setFirstPassword, type Account } from "./api";
import { MIN_PASSWORD } from "./password";
import { CloseIcon } from "./icons";

/** What the window says once it is done. */
type Done = { kind: "saved" } | { kind: "mailed"; to: string };

/** Sets the first password of an account a shop's own link made (ticket #2026): typed here,
 * or, when the shop changed its email on the start page, from a link mailed to that email. */
export function SetPasswordDialog({
  account,
  onSet,
  onClose,
}: {
  account: Account;
  /** The account now has a password. */
  onSet: (account: Account) => void;
  onClose: () => void;
}) {
  // Kept as it was when the window opened: once set, the account no longer says.
  const [byEmail] = useState(account.set_password === "by_email");
  const [password, setPassword] = useState("");
  const [done, setDone] = useState<Done | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const dialog = useRef<HTMLDivElement>(null);

  // Focus goes into the window, so Escape closes it, and back where it was after.
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    dialog.current?.querySelector<HTMLElement>("input:not([hidden])")?.focus();
    if (!dialog.current?.contains(document.activeElement)) dialog.current?.focus();
    return () => before?.focus();
  }, []);

  // The pressed button is gone once it is done.
  useEffect(() => {
    if (done) dialog.current?.focus();
  }, [done]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (sending) return;
    if (!byEmail && password.length < MIN_PASSWORD) {
      setError(`Use at least ${MIN_PASSWORD} characters.`);
      return;
    }
    setSending(true);
    setError(null);
    try {
      if (byEmail) {
        setDone({ kind: "mailed", to: await mailPasswordLink() });
      } else {
        onSet(await setFirstPassword(password));
        setDone({ kind: "saved" });
      }
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't reach the server. Try again.");
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="dialog-backdrop" onMouseDown={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Set a password"
        className="invite-dialog password-window"
        tabIndex={-1}
        ref={dialog}
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            onClose();
          }
        }}
      >
        <div className="invite-dialog-head">
          <h2>{done?.kind === "saved" ? "Password saved" : "Set a password"}</h2>
          <button
            type="button"
            className="icon-button tap-area"
            aria-label="Close"
            onClick={onClose}
          >
            <CloseIcon size={14} />
          </button>
        </div>
        {done ? (
          <div className="gate-form">
            <p className="invite-dialog-text" role="status">
              {done.kind === "saved"
                ? `Sign in anywhere with ${account.email} and your password.`
                : `Check your email. We sent a link to ${done.to}. It can take a minute to arrive.`}
            </p>
            <button type="button" className="gate-button" onClick={onClose}>
              Done
            </button>
          </div>
        ) : (
          <form className="gate-form" onSubmit={(event) => void submit(event)}>
            {byEmail ? (
              <>
                <p className="invite-dialog-text">
                  We'll email a link to {account.email}. Open it to choose your password.
                </p>
                <p className="invite-dialog-text">
                  After that, you sign in with this email and your password. The link you started
                  with won't open your ads anymore.
                </p>
                <p className="invite-dialog-text">
                  Not your email? Write to{" "}
                  <a className="gate-link tap-area" href="mailto:hello@adforge.media">
                    hello@adforge.media
                  </a>
                  .
                </p>
              </>
            ) : (
              <>
                <p className="invite-dialog-text">
                  Then you can sign in from anywhere with {account.email}. Your own link keeps
                  working too.
                </p>
                {/* For password managers: the account the password is for. */}
                <input
                  type="email"
                  autoComplete="username"
                  value={account.email}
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
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                  />
                </label>
                <p className="gate-hint">At least {MIN_PASSWORD} characters.</p>
              </>
            )}
            <button type="submit" className="gate-button" disabled={sending}>
              {byEmail ? "Email me the link" : "Save password"}
            </button>
            {error && (
              <p role="alert" className="gate-error">
                {error}
              </p>
            )}
          </form>
        )}
      </div>
    </div>
  );
}
