import { Fragment, useEffect, useId, useRef, useState, type FormEvent } from "react";
import {
  ApiError,
  EmailTakenError,
  ProductChangedError,
  openShopLink,
  pasteShopProduct,
  readShopLink,
  startShopLink,
  type Account,
  type ShopLinkAnswer,
  type ShopLinkPage,
} from "./api";
import { Gate } from "./Account";
import { suggestedEmail } from "./emailTypo";
import { viewerId } from "./pageSeen";

// How often the page asks whether the product was found.
export const PRODUCT_POLL_MS = 2_000;
// How long after the last key a pasted link is looked at.
export const PASTE_WAIT_MS = 500;

const COULD_NOT_REACH = "Couldn't reach the server. Try again.";

function said(error: unknown): string {
  return error instanceof ApiError ? error.message : COULD_NOT_REACH;
}

/** A product's address as a person reads it: no https:// or www., and broken over lines
 * after a slash or a dash rather than inside a word. */
function ShortAddress({ page }: { page: string }) {
  const short = page.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "");
  return short.split(/(?<=[/-])/).map((part, index) => (
    <Fragment key={index}>
      {part}
      <wbr />
    </Fragment>
  ));
}

/** The shop's own page (`/start/<token>`, ticket #2016): its product and email filled in and
 * one button. Pressing it makes the shop's account and lands in the chat; any later open of
 * the link lands there at once. */
export function StartPage({
  token,
  onSignedIn,
}: {
  token: string;
  onSignedIn: (account: Account, sessionId: string | null) => void;
}) {
  // undefined while asking.
  const [answer, setAnswer] = useState<ShopLinkAnswer | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  // Asked once per page load, however often React runs the effect: each ask counts as an open.
  const opening = useRef<Promise<ShopLinkAnswer> | null>(null);
  const signedIn = useRef(onSignedIn);
  useEffect(() => {
    signedIn.current = onSignedIn;
  });

  useEffect(() => {
    let stale = false;
    opening.current ??= openShopLink(token, viewerId());
    opening.current
      .then((found) => {
        if (stale) return;
        if (found.state === "in") signedIn.current(found.account, found.session);
        else setAnswer(found);
      })
      .catch(() => {
        if (!stale) setError("Couldn't open your page. Reload to try again.");
      });
    return () => {
      stale = true;
    };
  }, [token]);

  if (error !== null) {
    return (
      <Gate area="Shop's own link page">
        <p role="alert" className="gate-lead start-said">
          {error}
        </p>
      </Gate>
    );
  }
  if (answer === undefined || answer.state === "in") {
    return (
      <Gate area="Shop's own link page">
        <p role="status" className="gate-lead start-said">
          Opening your page...
        </p>
      </Gate>
    );
  }
  if (answer.state === "off") {
    return (
      <Gate area="Shop's own link page">
        <h1 className="gate-title">This link is off</h1>
        <p className="gate-lead start-said">Reply to the email it came in and ask for a new one.</p>
      </Gate>
    );
  }
  if (answer.state === "staff" || answer.state === "sign_in") {
    return (
      <Gate area="Shop's own link page">
        <p className="gate-lead">{answer.detail}</p>
        <a className="gate-link tap-area" href="/">
          {answer.state === "staff" ? "Open AdForge" : "Sign in"}
        </a>
      </Gate>
    );
  }
  if (answer.state === "locked") {
    return (
      <LockedLink
        token={token}
        onOpened={(found) => {
          if (found.state === "in") onSignedIn(found.account, found.session);
          else setAnswer(found);
        }}
      />
    );
  }
  return <StartForm token={token} opened={answer} onSignedIn={onSignedIn} />;
}

/** A link staff locked, in a browser it doesn't know: it opens with the shop's email. Nothing
 * here says whose it is. */
function LockedLink({
  token,
  onOpened,
}: {
  token: string;
  onOpened: (answer: ShopLinkAnswer) => void;
}) {
  const [email, setEmail] = useState("");
  const [refused, setRefused] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (asking) return;
    setAsking(true);
    setRefused(null);
    try {
      const answer = await openShopLink(token, viewerId(), email.trim());
      if (answer.state === "locked") setRefused(answer.detail);
      else return onOpened(answer);
    } catch (e) {
      setRefused(said(e));
    }
    setAsking(false);
  }

  return (
    <Gate area="Shop's own link page">
      <h1 className="gate-title start-title">Type your email to open this link</h1>
      <p className="gate-lead start-lead">Use the email this link was sent to.</p>
      <form className="gate-form" onSubmit={(event) => void submit(event)}>
        <label className="gate-field">
          <span>Your email</span>
          <input
            type="email"
            autoComplete="email"
            required
            autoFocus
            value={email}
            onChange={(event) => {
              setEmail(event.target.value);
              setRefused(null);
            }}
          />
        </label>
        {refused && (
          <p role="alert" className="gate-error">
            {refused}
          </p>
        )}
        <button type="submit" className="gate-button" disabled={asking}>
          {asking ? "Opening..." : "Open"}
        </button>
      </form>
    </Gate>
  );
}

function StartForm({
  token,
  opened,
  onSignedIn,
}: {
  token: string;
  opened: ShopLinkPage;
  onSignedIn: (account: Account, sessionId: string | null) => void;
}) {
  const [product, setProduct] = useState(opened.product);
  // Counts the times the link's product had changed under the page: each shows the row afresh.
  const [productChanges, setProductChanges] = useState(0);
  const [productReady, setProductReady] = useState(product.search === "found");
  const [email, setEmail] = useState(opened.email);
  const [changingEmail, setChangingEmail] = useState(false);
  // The spelling the shop typed before taking the hint; kept beside the one it took.
  const [mistyped, setMistyped] = useState<{ was: string; now: string } | null>(null);
  const [taken, setTaken] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);

  async function showProductNow() {
    const now = await readShopLink(token).catch(() => null);
    if (now === null) return;
    setProduct(now);
    setProductChanges((times) => times + 1);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (starting || !productReady) return;
    setStarting(true);
    setError(null);
    setTaken(null);
    const typed = email.trim();
    const other = mistyped?.now === typed ? mistyped.was : (suggestedEmail(typed) ?? "");
    try {
      const { account, session } = await startShopLink(
        token,
        product.page,
        typed,
        changingEmail ? other : "",
        viewerId(),
      );
      onSignedIn(account, session);
    } catch (e) {
      if (e instanceof EmailTakenError) setTaken(typed);
      else setError(said(e));
      if (e instanceof ProductChangedError) await showProductNow();
      setStarting(false);
    }
  }

  return (
    <Gate area="Shop's own link page">
      <h1 className="gate-title start-title">Make a free video ad for {opened.shop}</h1>
      <p className="gate-lead start-lead">It makes the ad for you from your product page.</p>
      <form className="gate-form" onSubmit={(event) => void submit(event)}>
        <ProductPart
          key={productChanges}
          token={token}
          product={product}
          onProduct={setProduct}
          onReady={setProductReady}
        />
        <EmailPart
          email={email}
          changing={changingEmail}
          onChanging={() => setChangingEmail(true)}
          onEmail={(typed) => {
            setEmail(typed);
            setTaken(null);
          }}
          onSuggested={(now) => {
            setMistyped({ was: email.trim(), now });
            setEmail(now);
            setTaken(null);
          }}
        />
        {taken !== null && (
          <p role="alert" className="gate-error">
            {taken} already has an AdForge account.{" "}
            <a className="gate-link tap-area" href="/">
              Sign in
            </a>{" "}
            or use another email.
          </p>
        )}
        <button type="submit" className="gate-button" disabled={starting || !productReady}>
          {starting ? "Starting your ad..." : "Make my ad"}
        </button>
        {error && (
          <p role="alert" className="gate-error">
            {error}
          </p>
        )}
      </form>
      <p className="gate-note start-fine">Free. No card. No password.</p>
    </Gate>
  );
}

type Product = ShopLinkPage["product"];

/** What the ad will be about: the product found for the shop, a wait while it is being found,
 * or a box to paste a product's link into. `onReady` says whether an ad can start on it. */
function ProductPart({
  token,
  product,
  onProduct,
  onReady,
}: {
  token: string;
  product: Product;
  onProduct: (product: Product) => void;
  onReady: (ready: boolean) => void;
}) {
  const [changing, setChanging] = useState(product.search === "not_found");
  const [typed, setTyped] = useState("");
  // The pasted link the product shown came from; another one typed since isn't looked at yet.
  const [lookedAt, setLookedAt] = useState("");
  const [refused, setRefused] = useState<{ link: string; why: string } | null>(null);
  const hintId = useId();

  const looking = product.search === "looking";
  const pasted = typed.trim();
  const waiting = changing && pasted !== "" && pasted !== lookedAt;
  const why = refused?.link === pasted ? refused.why : null;
  const ready = product.search === "found" && !waiting;
  useEffect(() => onReady(ready), [onReady, ready]);

  // Follows the search until it ends, unless the shop is already pasting a link.
  useEffect(() => {
    if (!looking) return;
    let stale = false;
    const timer = window.setInterval(() => {
      readShopLink(token)
        .then((now) => {
          if (stale) return;
          // Started in another tab, or switched off: the page's own open says which.
          if (now === null) window.location.reload();
          else if (now.search !== "looking") {
            if (now.search === "not_found") setChanging(true);
            onProduct(now);
          }
        })
        .catch(() => undefined); // Asked again in a moment.
    }, PRODUCT_POLL_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [looking, token, onProduct]);

  useEffect(() => {
    if (!waiting) return;
    let stale = false;
    const timer = window.setTimeout(() => {
      pasteShopProduct(token, pasted)
        .then((found) => {
          if (stale) return;
          setLookedAt(pasted);
          onProduct(found);
        })
        .catch((e: unknown) => {
          if (!stale) setRefused({ link: pasted, why: said(e) });
        });
    }, PASTE_WAIT_MS);
    return () => {
      stale = true;
      window.clearTimeout(timer);
    };
  }, [waiting, pasted, token, onProduct]);

  if (looking) {
    return (
      <div className="start-row" role="status">
        <span className="start-photo">
          <span className="spinner" aria-hidden />
        </span>
        <span className="start-row-words">
          <span className="start-row-label">Product</span>
          <span className="start-row-value">Finding your product…</span>
        </span>
      </div>
    );
  }
  if (!changing) {
    return (
      <div className="start-row">
        <ProductPhoto photo={product.photo} />
        <span className="start-row-words">
          <span className="start-row-label">Product</span>
          {product.name && <span className="start-row-value">{product.name}</span>}
          <span className="start-row-address">
            <ShortAddress page={product.page} />
          </span>
        </span>
        <button
          type="button"
          className="gate-link start-change tap-area"
          aria-label="Change product"
          onClick={() => setChanging(true)}
        >
          Change
        </button>
      </div>
    );
  }
  const found = product.search === "found";
  return (
    <>
      <label className="gate-field">
        <span>{found ? "Product" : "Which product do you want an ad for?"}</span>
        <input
          type="text"
          inputMode="url"
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          placeholder="Paste the link to its page"
          autoFocus={found}
          aria-describedby={hintId}
          aria-invalid={why !== null || undefined}
          value={typed}
          onChange={(event) => {
            setTyped(event.target.value);
            setRefused(null);
          }}
        />
      </label>
      <div id={hintId} className="start-under-box" aria-live="polite">
        {why !== null ? (
          <p className="gate-error">{why}</p>
        ) : waiting ? (
          <div className="start-row">
            <span className="start-photo">
              <span className="spinner" aria-hidden />
            </span>
            <span className="start-row-words">
              <span className="start-row-value">Looking at that page…</span>
            </span>
          </div>
        ) : (
          found && (
            <div className="start-row">
              <ProductPhoto photo={product.photo} />
              <span className="start-row-words">
                <span className="start-row-value">
                  {product.name || <ShortAddress page={product.page} />}
                </span>
                <span className="start-row-address">
                  {pasted === "" ? (
                    <ShortAddress page={product.page} />
                  ) : product.name ? (
                    "Found. This is the one the ad will be about."
                  ) : (
                    "We couldn't show its photo, but the ad will be about this page."
                  )}
                </span>
              </span>
            </div>
          )
        )}
      </div>
    </>
  );
}

/** The product's photo from the shop's own site, or nothing when it has none or it
 * won't load. */
function ProductPhoto({ photo }: { photo: string }) {
  const [failed, setFailed] = useState<string | null>(null);
  if (!photo || failed === photo) return null;
  return (
    <img
      className="start-photo"
      src={photo}
      alt=""
      referrerPolicy="no-referrer"
      onError={() => setFailed(photo)}
    />
  );
}

/** Where the ads are saved: the email the link was sent to, or a box to type another, with a
 * hint when a common mail domain looks mistyped. */
function EmailPart({
  email,
  changing,
  onChanging,
  onEmail,
  onSuggested,
}: {
  email: string;
  changing: boolean;
  onChanging: () => void;
  onEmail: (email: string) => void;
  onSuggested: (email: string) => void;
}) {
  const box = useRef<HTMLInputElement>(null);
  if (!changing) {
    return (
      <div className="start-row">
        <span className="start-row-words">
          <span className="start-row-label">Your ads will be saved under</span>
          <span className="start-row-value start-row-email">{email}</span>
        </span>
        <button
          type="button"
          className="gate-link start-change tap-area"
          aria-label="Change email"
          onClick={onChanging}
        >
          Change
        </button>
      </div>
    );
  }
  const suggested = suggestedEmail(email.trim());
  return (
    <>
      <label className="gate-field">
        <span>Email to save your ads under</span>
        <input
          ref={box}
          type="email"
          autoComplete="email"
          required
          autoFocus
          value={email}
          onChange={(event) => onEmail(event.target.value)}
        />
      </label>
      <div className="start-under-box" aria-live="polite">
        {suggested !== null && (
          <p className="start-hint">
            Did you mean{" "}
            <button
              type="button"
              className="gate-link tap-area"
              onClick={() => {
                onSuggested(suggested);
                box.current?.focus();
              }}
            >
              {suggested}
            </button>
            ?
          </p>
        )}
      </div>
    </>
  );
}
