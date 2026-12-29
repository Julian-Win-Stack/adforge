import { useEffect, useState, type FormEvent } from "react";
import {
  ApiError,
  makePaidAccount,
  readPayDone,
  readPayLink,
  startPayLink,
  type PayDone,
  type PayLinkPage,
  type ShopOffer,
} from "./api";
import { MIN_PASSWORD } from "./password";
import { OfferBox } from "./OfferBox";
import { startPayRecording, viewerId } from "./pageSeen";

const COULD_NOT_REACH = "Couldn't reach the server. Reload the page to try again.";

/** Whether the page was opened at `/pay`: the pay link is for anyone, signed in or not. */
export function payInPath(): boolean {
  return /^\/pay\/?$/.test(window.location.pathname);
}

function said(error: unknown): string {
  return error instanceof ApiError ? error.message : "Couldn't reach the server. Try again.";
}

/** The public pay link, `/pay` (ticket #1989): the offer box a new account sees with one
 * email box above its button (filled from `?email=`, left out for a signed-in account), or,
 * back from Stripe with `?done=`, the done page. */
export function PayPage() {
  const [query] = useState(() => new URLSearchParams(window.location.search));
  const done = query.get("done");
  useEffect(() => {
    document.title = "Pay · AdForge";
  }, []);
  return (
    <main className="pay-page">
      <div className="pay-page-column">
        {done ? <DonePage token={done} /> : <PayForm email={query.get("email") ?? ""} />}
      </div>
    </main>
  );
}

/** Ready to type in, with the page still at its top: on a phone the box starts below the note and
 * the video, and the browser's own way would scroll past them. */
const focusInPlace = (box: HTMLInputElement | null) => box?.focus({ preventScroll: true });

/** Everything a box says: two boxes that read the same offer the same. */
const words = (box: ShopOffer) =>
  JSON.stringify([
    box.kind,
    box.founder_note,
    box.lines,
    box.note,
    box.button,
    box.button_note,
    box.small_print,
  ]);

function PayForm({ email: given }: { email: string }) {
  // undefined while asking, null when the server couldn't be reached.
  const [page, setPage] = useState<PayLinkPage | null | undefined>(undefined);
  const [email, setEmail] = useState(given);
  // The email the box on the page was read for: a shop can have a price of its own.
  const [boxFor, setBoxFor] = useState(given);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [nothing, setNothing] = useState<string | null>(null);

  useEffect(() => {
    let stale = false;
    readPayLink(given || null)
      .then((found) => {
        if (!stale) setPage(found);
      })
      .catch(() => {
        if (!stale) setPage(null);
      });
    return () => {
      stale = true;
    };
  }, [given]);

  useEffect(() => startPayRecording(), []);

  async function go(event?: FormEvent) {
    event?.preventDefault();
    if (busy || !page?.open) return;
    if (!page.account && !email.trim()) {
      setError("Type your email, like you@shop.com.");
      return;
    }
    setBusy(true);
    setError(null);
    setNothing(null);
    try {
      const typed = email.trim();
      if (!page.account && typed.toLowerCase() !== boxFor.trim().toLowerCase()) {
        const theirs = await readPayLink(typed);
        setBoxFor(typed);
        if (!theirs.open || !theirs.box || !page.box || words(theirs.box) !== words(page.box)) {
          // Never on to Stripe from a box that says another price.
          setPage(theirs);
          setNothing("This is the offer for the email you typed. Press the button to go on.");
          setBusy(false);
          return;
        }
      }
      const opened = await startPayLink(page.account ? "" : email.trim(), viewerId());
      if (opened.url === null) {
        setNothing(opened.detail);
        setBusy(false);
      } else window.location.assign(opened.url);
    } catch (e) {
      setError(said(e));
      setBusy(false);
    }
  }

  if (page === undefined)
    return (
      <p className="pay-page-said" role="status">
        Opening...
      </p>
    );
  if (page === null)
    return (
      <p className="pay-page-said" role="alert">
        {COULD_NOT_REACH}
      </p>
    );
  if (!page.open)
    return (
      <p className="pay-page-said" role="status">
        {page.detail}
      </p>
    );
  if (!page.box)
    return (
      <>
        <p className="pay-page-for">For your account {page.account}</p>
        <p className="pay-page-said" role="status">
          {page.detail}
        </p>
      </>
    );
  return (
    <form className="pay-page-form" onSubmit={(event) => void go(event)} noValidate>
      {page.account && <p className="pay-page-for">For your account {page.account}</p>}
      <OfferBox
        founderNote={page.box.founder_note}
        founderVideo={page.box.video}
        lines={page.box.lines}
        note={page.box.note}
        button={page.box.button}
        buttonNote={page.box.button_note}
        smallPrint={page.box.small_print}
        termsUrl={page.box.terms_url}
        onPress={() => void go()}
        busy={busy}
        seenAs="pay"
        beforeButton={
          !page.account && (
            <label className="gate-field pay-page-email">
              <span>Your email</span>
              <input
                type="email"
                autoComplete="email"
                required
                ref={given ? undefined : focusInPlace}
                placeholder="you@shop.com"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
              />
            </label>
          )
        }
      />
      {nothing && (
        <p className="pay-page-said" role="status">
          {nothing}
        </p>
      )}
      {error && (
        <p role="alert" className="gate-error">
          {error}
        </p>
      )}
    </form>
  );
}

function DonePage({ token }: { token: string }) {
  // undefined while asking, null when the link names no page.
  const [done, setDone] = useState<PayDone | null | undefined>(undefined);
  const [failed, setFailed] = useState(false);
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let stale = false;
    readPayDone(token)
      .then((found) => {
        if (stale) return;
        if (found?.state === "not_finished") {
          // Left Stripe's page without finishing: the pay page again, email kept.
          window.location.replace(`/pay?email=${encodeURIComponent(found.email)}`);
          return;
        }
        setDone(found);
      })
      .catch(() => {
        if (!stale) setFailed(true);
      });
    return () => {
      stale = true;
    };
  }, [token]);

  async function make(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await makePaidAccount(token, password);
      window.location.assign("/");
    } catch (e) {
      setError(said(e));
      setBusy(false);
    }
  }

  if (failed)
    return (
      <p className="pay-page-said" role="alert">
        {COULD_NOT_REACH}
      </p>
    );
  if (done === undefined || done?.state === "not_finished")
    return (
      <p className="pay-page-said" role="status">
        Checking your card...
      </p>
    );
  if (done === null)
    return (
      <p className="pay-page-said" role="alert">
        This link isn't one we know. Open the pay link again.
      </p>
    );
  return (
    <div className="pay-done" data-area="Pay done">
      <h1 className="pay-done-title">
        {done.state === "make_account" || done.state === "set_password" ? "Almost there" : "Done"}
      </h1>
      {done.line && <p className="pay-done-line">{done.line}</p>}
      {done.state === "account" && (
        // As back from Stripe: the app then asks for a password, if the account has none.
        <a className="gate-button pay-done-open" href="/?card=saved">
          Open AdForge
        </a>
      )}
      {done.state === "later" && (
        <p className="pay-done-line">
          Make your account from the link we emailed to {done.email}, or sign up with this same
          email. Your card is on it.
        </p>
      )}
      {done.state === "set_password" && (
        <p className="pay-done-line">
          One more step: open the email we sent to {done.email}, tap the link and choose a password.
          Your card is then on your account, with the ads you already made.
        </p>
      )}
      {done.state === "make_account" && (
        <form className="gate-form" onSubmit={(event) => void make(event)}>
          <p className="pay-done-line">Choose a password to make your account.</p>
          <label className="gate-field">
            <span>Email</span>
            <input type="email" autoComplete="username" value={done.email} readOnly />
          </label>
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
          <button type="submit" className="gate-button" disabled={busy}>
            Make my account
          </button>
          {error && (
            <p role="alert" className="gate-error">
              {error}
            </p>
          )}
        </form>
      )}
    </div>
  );
}
