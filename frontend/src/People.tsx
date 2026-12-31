import { useEffect, useState } from "react";
import {
  ApiError,
  cardTotals,
  changeFreeAds,
  chargeCard,
  chargePreview,
  chargeTheCards,
  chargeWaitingCard,
  listPeople,
  listWaitingCards,
  payLinkFor,
  removeCard,
  removeWaitingCard,
  setPrice,
  type CardTotals,
  type ChargePreview,
  type PaymentCard,
  type Person,
  type WaitingCard,
} from "./api";
import { SHOWN_MS } from "./CopyAdLinks";
import { CloseIcon } from "./icons";

/** Staff's Copy pay link (ticket #1989): copies the pay link, filled with the email when
 * one is given, and says "Copied" for a moment. */
export function CopyPayLink({ email }: { email?: string }) {
  const [shown, setShown] = useState<"copied" | "failed" | null>(null);
  useEffect(() => {
    if (shown === null) return;
    const back = window.setTimeout(() => setShown(null), SHOWN_MS);
    return () => window.clearTimeout(back);
  }, [shown]);
  return (
    <button
      type="button"
      className="text-button"
      onClick={() => {
        navigator.clipboard
          .writeText(payLinkFor(email))
          .then(() => setShown("copied"))
          .catch(() => setShown("failed"));
      }}
    >
      {shown === "copied" ? "Copied" : shown === "failed" ? "Couldn't copy" : "Copy pay link"}
    </button>
  );
}

/** How long ago an ask was made, as the row says it: "Asked 2 h ago". */
export function askedAgo(askedAt: string, now: number = Date.now()): string {
  const minutes = Math.max(0, Math.floor((now - new Date(askedAt).getTime()) / 60_000));
  if (minutes < 1) return "Asked just now";
  if (minutes < 60) return `Asked ${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `Asked ${hours} h ago`;
  return `Asked ${Math.floor(hours / 24)} d ago`;
}

function counts(person: Person): string {
  return `Ads: ${person.ads_started} started · ${person.ads_left} left`;
}

function CostLine({ person }: { person: Person }) {
  if (!person.paused) {
    return (
      <span className="people-numbers">
        Cost so far ${person.spent_usd} · pauses at ${person.ceiling_usd}
      </span>
    );
  }
  return (
    <strong className="people-paused">
      Paused at ${person.ceiling_usd} · cost so far ${person.spent_usd}
    </strong>
  );
}

/** Whether what is typed in the search box is in one of these, case ignored. */
export function fits(typed: string, ...words: string[]): boolean {
  const wanted = typed.trim().toLowerCase();
  return words.some((one) => one.toLowerCase().includes(wanted));
}

/** A row's free ads: how many it has and how many it used. */
export function freeAdsLine(person: Person): string {
  const ads = `${person.free_ads} free ad${person.free_ads === 1 ? "" : "s"}`;
  return `${ads} · ${person.free_used} used`;
}

/** A row's price for the founding offer, or null while the offer is off. */
export function priceLine(person: Person): string | null {
  if (person.price === undefined) return null;
  const own = person.own_price != null && person.own_price === person.price;
  return `Price ${dollars(person.price)}${own ? " · only for this shop" : ""}`;
}

function day(at: string): string {
  return new Date(at).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

/** A row's founding offer card in a few words (spec #1544). `price` is what it was charged. */
export function cardLine(card: PaymentCard, price?: number): string {
  const brand = card.brand ? card.brand[0].toUpperCase() + card.brand.slice(1) : "Card";
  if (card.state === "on_file") return `Card on file · ${brand} ${card.last4} · ${day(card.at)}`;
  if (card.state === "paid") {
    const paid = price === undefined ? "Paid" : `Paid ${dollars(price)}`;
    return [paid, ...(card.last4 ? [`${brand} ${card.last4}`] : []), day(card.at)].join(" · ");
  }
  if (card.state === "failed")
    return card.reason ? `Payment failed · ${card.reason}` : "Payment failed";
  return "Card removed";
}

/** The top of People while the offer is on. */
export function totalsLine(totals: CardTotals): string {
  return [
    `${totals.on_file} card${totals.on_file === 1 ? "" : "s"} on file`,
    `${totals.taken} of ${totals.spots} spots`,
    `${totals.paid} paid`,
    `${totals.failed} failed`,
    `$${totals.paid_usd} paid in`,
  ].join(" · ");
}

// How often People asks whether a run of Charge the cards has ended.
export const CHARGE_POLL_MS = 3000;

function dollars(amount: number): string {
  return `$${amount.toLocaleString("en-US")}`;
}

/** The confirm step's question: how many cards and the total, before anything is charged. */
export function chargeQuestion(preview: ChargePreview): string {
  const cards = `${preview.cards} card${preview.cards === 1 ? "" : "s"}`;
  return `Charge ${cards}, ${dollars(preview.total_usd)} in all? Each is charged once, now.`;
}

/** The step behind a row's Charge: this one card, at once. */
function ChargeConfirm({
  who,
  price,
  busy,
  onCharge,
  onCancel,
}: {
  who: string;
  price: number;
  busy: boolean;
  onCharge: () => void;
  onCancel: () => void;
}) {
  return (
    <>
      <span className="people-confirm">
        Charge {who} {dollars(price)} now?
      </span>
      <button
        type="button"
        className="text-button primary tap-area"
        disabled={busy}
        onClick={onCharge}
      >
        {busy ? "Charging..." : "Charge"}
      </button>
      <button type="button" className="text-button tap-area" disabled={busy} onClick={onCancel}>
        Cancel
      </button>
    </>
  );
}

/** The step behind a row's Change price: a price for this shop alone, or everyone's again. */
function PriceForm({
  person,
  busy,
  onSave,
  onCancel,
}: {
  person: Person;
  busy: boolean;
  onSave: (price: number | null) => void;
  onCancel: () => void;
}) {
  const [typed, setTyped] = useState(String(person.own_price ?? person.price));
  const price = /^\d+$/.test(typed.trim()) ? Number(typed) : 0;
  return (
    <form
      className="people-price-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (price > 0 && !busy) onSave(price);
      }}
    >
      <label className="people-confirm people-price-field">
        Price for this shop ($)
        <input
          inputMode="numeric"
          className="staff-search"
          autoFocus
          value={typed}
          onChange={(event) => setTyped(event.target.value)}
        />
      </label>
      <button type="submit" className="text-button primary" disabled={busy || price === 0}>
        Save
      </button>
      {person.own_price != null && (
        <button type="button" className="text-button" disabled={busy} onClick={() => onSave(null)}>
          Back to {dollars(person.normal_price ?? 0)}
        </button>
      )}
      <button type="button" className="text-button" onClick={onCancel}>
        Cancel
      </button>
    </form>
  );
}

/** Staff only (spec #1535): every account that is not staff, those that asked for more ads
 * first, with what each has made and cost, and its free ads with a minus and a plus. */
export function PeopleDialog({
  onClose,
  onActivity,
}: {
  onClose: () => void;
  /** Opens Activity on an account. */
  onActivity: (person: number) => void;
}) {
  const [typed, setTyped] = useState("");
  const [people, setPeople] = useState<Person[] | null>(null);
  const [adding, setAdding] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [totals, setTotals] = useState<CardTotals | null>(null);
  // Cards kept from the pay link for emails with no account yet (ticket #1989).
  const [waiting, setWaiting] = useState<WaitingCard[]>([]);
  const [confirmingWaiting, setConfirmingWaiting] = useState<string | null>(null);
  const [waitingNote, setWaitingNote] = useState<string | null>(null);
  // The row whose Remove card waits for its confirm.
  const [confirming, setConfirming] = useState<number | null>(null);
  // The row whose Charge waits for its confirm: an account, or the email a card waits for.
  const [charging, setCharging] = useState<number | string | null>(null);
  // The row whose Change price is open.
  const [pricing, setPricing] = useState<number | null>(null);
  const [notes, setNotes] = useState<Record<number, string>>({});
  // Charge the cards (spec #1544): what a press charges, null while the offer is off.
  const [preview, setPreview] = useState<ChargePreview | null>(null);
  const [confirmingCharge, setConfirmingCharge] = useState(false);
  const [pressing, setPressing] = useState(false);
  const running = preview?.running ?? false;

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    return () => before?.focus();
  }, []);

  useEffect(() => {
    let stale = false;
    listPeople()
      .then((found) => {
        if (!stale) setPeople(found);
      })
      .catch((e: unknown) => {
        if (!stale)
          setError(e instanceof ApiError ? e.message : "Couldn't load Free ads and cards.");
      });
    listWaitingCards()
      .then((found) => {
        if (!stale) setWaiting(found);
      })
      .catch(() => {
        // The accounts still show.
      });
    cardTotals()
      .then((found) => {
        if (!stale) setTotals(found);
      })
      .catch(() => {
        // The rows still show; the totals are a summary.
      });
    chargePreview()
      .then((found) => {
        if (!stale) setPreview(found);
      })
      .catch(() => {
        // Without it there is no button; the rows still show.
      });
    return () => {
      stale = true;
    };
  }, []);

  const shownPeople = people?.filter((one) => fits(typed, one.shop, one.email)) ?? [];
  const shownWaiting = waiting.filter((one) => fits(typed, one.email));

  // While a run is going, ask until it ends, then show the rows and totals it left.
  useEffect(() => {
    if (!running) return;
    let stale = false;
    const timer = window.setInterval(() => {
      chargePreview()
        .then(async (found) => {
          if (stale || found === null || found.running) return;
          const [rows, sums, cards] = await Promise.all([
            listPeople(),
            cardTotals(),
            listWaitingCards().catch(() => null),
          ]);
          if (stale) return;
          setPeople(rows);
          if (cards) setWaiting(cards);
          setTotals(sums);
          setPreview(found);
        })
        .catch(() => {
          // Asked again at the next tick.
        });
    }, CHARGE_POLL_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [running]);

  // The confirm names the cards as they are now, not as they were when People opened.
  async function askToCharge() {
    const now = await chargePreview().catch(() => preview);
    setPreview(now);
    if (now && !now.running && now.cards > 0) setConfirmingCharge(true);
  }

  async function charge() {
    if (pressing) return;
    setPressing(true);
    setError(null);
    try {
      const started = await chargeTheCards();
      setConfirmingCharge(false);
      if (!started.running) {
        const [rows, sums, cards] = await Promise.all([
          listPeople(),
          cardTotals(),
          listWaitingCards().catch(() => null),
        ]);
        setPeople(rows);
        if (cards) setWaiting(cards);
        setTotals(sums);
      }
      setPreview(started);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "That didn't go through. Try again.");
    } finally {
      setPressing(false);
    }
  }

  // The confirm names the price as it is now, not as it was when the page opened.
  async function askToChargeOne(row: Person | WaitingCard) {
    if (adding !== null) return;
    setAdding("id" in row ? row.id : -1);
    setError(null);
    try {
      if ("id" in row) setPeople(await listPeople());
      else setWaiting(await listWaitingCards());
      setCharging("id" in row ? row.id : row.email);
    } catch {
      setError("Couldn't read the price it has now. Nothing was charged. Try again.");
    } finally {
      setAdding(null);
    }
  }

  async function chargeOne(row: Person | WaitingCard, price: number) {
    if (adding !== null) return;
    setAdding("id" in row ? row.id : -1);
    setError(null);
    try {
      if ("id" in row) {
        const charged = await chargeCard(row.id, price);
        setPeople((all) => all?.map((one) => (one.id === charged.id ? charged : one)) ?? all);
        setNotes((all) => ({ ...all, [charged.id]: charged.detail ?? "" }));
      } else {
        const answer = await chargeWaitingCard(row.email, price);
        setWaiting(answer.waiting);
        setWaitingNote(answer.detail ?? null);
      }
      setCharging(null);
      const [sums, left] = await Promise.all([
        cardTotals().catch(() => totals),
        chargePreview().catch(() => preview),
      ]);
      setTotals(sums);
      setPreview(left);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "That didn't go through. Try again.");
    } finally {
      setAdding(null);
    }
  }

  async function takeCardOff(person: Person) {
    if (adding !== null) return;
    setAdding(person.id);
    setError(null);
    try {
      const row = await removeCard(person.id);
      setPeople((all) => all?.map((one) => (one.id === row.id ? row : one)) ?? all);
      setConfirming(null);
      if (row.detail) setNotes((all) => ({ ...all, [row.id]: row.detail as string }));
      setTotals(await cardTotals().catch(() => null));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "That didn't go through. Try again.");
    } finally {
      setAdding(null);
    }
  }

  async function savePrice(person: Person, price: number | null) {
    if (adding !== null) return;
    setAdding(person.id);
    setError(null);
    try {
      const row = await setPrice(person.id, price);
      setPeople((all) => all?.map((one) => (one.id === row.id ? row : one)) ?? all);
      setPricing(null);
      // The confirm of Charge the cards names the total.
      setPreview(await chargePreview().catch(() => preview));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "That didn't go through. Try again.");
    } finally {
      setAdding(null);
    }
  }

  async function takeWaitingCardOff(email: string) {
    if (adding !== null) return;
    setAdding(-1);
    setError(null);
    try {
      const answer = await removeWaitingCard(email);
      setWaiting(answer.waiting);
      setConfirmingWaiting(null);
      setWaitingNote(answer.detail ?? null);
      setTotals(await cardTotals().catch(() => null));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "That didn't go through. Try again.");
    } finally {
      setAdding(null);
    }
  }

  async function changeBy(person: Person, by: 1 | -1) {
    if (adding !== null) return;
    setAdding(person.id);
    setError(null);
    try {
      const row = await changeFreeAds(person.id, by);
      setPeople((all) => all?.map((one) => (one.id === row.id ? row : one)) ?? all);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "That didn't go through. Try again.");
    } finally {
      setAdding(null);
    }
  }

  return (
    <div className="dialog-backdrop" onMouseDown={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Free ads and cards"
        className="invite-dialog people-dialog"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            onClose();
          }
        }}
      >
        <div className="invite-dialog-head">
          <h2>Free ads and cards</h2>
          <button type="button" className="icon-button" aria-label="Close" onClick={onClose}>
            <CloseIcon size={14} />
          </button>
        </div>
        {preview && (
          <div className={`people-charge${confirmingCharge ? " people-charge-confirm" : ""}`}>
            {confirmingCharge ? (
              <>
                <span className="people-confirm">{chargeQuestion(preview)}</span>
                <button
                  type="button"
                  className="text-button primary"
                  disabled={pressing}
                  onClick={() => void charge()}
                >
                  Charge
                </button>
                <button
                  type="button"
                  className="text-button"
                  disabled={pressing}
                  onClick={() => setConfirmingCharge(false)}
                >
                  Cancel
                </button>
              </>
            ) : (
              <button
                type="button"
                className="gate-button people-charge-button"
                disabled={running || preview.cards === 0}
                onClick={() => void askToCharge()}
              >
                {running
                  ? "Charging the cards..."
                  : preview.cards === 0
                    ? "No cards to charge"
                    : "Charge the cards"}
              </button>
            )}
          </div>
        )}
        {totals && <p className="people-totals">{totalsLine(totals)}</p>}
        {preview && (
          <div className="people-pay-link">
            <span className="people-numbers">Anyone can add their card at the pay link.</span>
            <CopyPayLink />
          </div>
        )}
        {waitingNote && <p className="people-numbers">{waitingNote}</p>}
        {people !== null && people.length + waiting.length > 0 && (
          <input
            type="search"
            className="staff-search"
            aria-label="Search a shop or email"
            placeholder="Search a shop or email"
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
          />
        )}
        {people !== null &&
          people.length + waiting.length > 0 &&
          shownPeople.length + shownWaiting.length === 0 && (
            <p className="invite-dialog-text">No shop fits.</p>
          )}
        {shownWaiting.length > 0 && (
          <ul className="people-list" aria-label="Cards waiting for an account">
            {shownWaiting.map((row) => (
              <li key={row.email} className="people-row" aria-label={row.email}>
                <div className="people-row-text">
                  <span className="people-email">{row.email}</span>
                  <span className="people-numbers">No account yet</span>
                  <span className={`people-card people-card-${row.card.state}`}>
                    {cardLine(row.card, row.price)}
                  </span>
                </div>
                <div
                  className={`people-row-actions${confirmingWaiting === row.email || charging === row.email ? " people-row-confirm" : ""}`}
                >
                  {charging === row.email && row.card.state === "on_file" ? (
                    <ChargeConfirm
                      who={row.email}
                      price={row.price}
                      busy={adding !== null}
                      onCharge={() => void chargeOne(row, row.price)}
                      onCancel={() => setCharging(null)}
                    />
                  ) : confirmingWaiting === row.email ? (
                    <>
                      <span className="people-confirm">Remove this card? It won't be charged.</span>
                      <button
                        type="button"
                        className="text-button primary"
                        disabled={adding !== null}
                        onClick={() => void takeWaitingCardOff(row.email)}
                      >
                        Remove
                      </button>
                      <button
                        type="button"
                        className="text-button"
                        onClick={() => setConfirmingWaiting(null)}
                      >
                        Keep
                      </button>
                    </>
                  ) : (
                    <>
                      {preview && row.card.state === "on_file" && (
                        <button
                          type="button"
                          className="text-button tap-area"
                          disabled={adding !== null || running}
                          onClick={() => void askToChargeOne(row)}
                        >
                          Charge {dollars(row.price)}
                        </button>
                      )}
                      {(row.card.state === "on_file" || row.card.state === "failed") && (
                        <button
                          type="button"
                          className="text-button"
                          disabled={adding !== null}
                          onClick={() => setConfirmingWaiting(row.email)}
                        >
                          Remove card
                        </button>
                      )}
                      <CopyPayLink email={row.email} />
                    </>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
        {people === null && !error && (
          <p className="invite-dialog-text" role="status">
            Getting the accounts...
          </p>
        )}
        {people !== null && people.length === 0 && (
          <p className="invite-dialog-text">No one has made an account yet.</p>
        )}
        {shownPeople.length > 0 && (
          <ul className="people-list">
            {shownPeople.map((person) => (
              <li key={person.id} className="people-row" aria-label={person.email}>
                <div className="people-row-text">
                  <span className="people-name">
                    {person.shop && <strong>{person.shop}</strong>}{" "}
                    <span className="people-email" data-shop={person.shop ? true : undefined}>
                      {person.email}
                    </span>
                  </span>
                  <span className="people-numbers">{counts(person)}</span>
                  <CostLine person={person} />
                  {person.asked_at && (
                    <span className="people-asked">{askedAgo(person.asked_at)}</span>
                  )}
                  {person.card && (
                    <span className={`people-card people-card-${person.card.state}`}>
                      {cardLine(person.card, person.price)}
                    </span>
                  )}
                  {priceLine(person) && <span className="people-numbers">{priceLine(person)}</span>}
                  {notes[person.id] && <span className="people-numbers">{notes[person.id]}</span>}
                  <button
                    type="button"
                    className="to-send-more people-activity tap-area"
                    onClick={() => onActivity(person.id)}
                  >
                    Their activity
                  </button>
                </div>
                <div
                  className={`people-row-actions${[confirming, pricing, charging].includes(person.id) ? " people-row-confirm" : ""}`}
                >
                  {pricing === person.id ? (
                    <PriceForm
                      person={person}
                      busy={adding !== null}
                      onSave={(price) => void savePrice(person, price)}
                      onCancel={() => setPricing(null)}
                    />
                  ) : charging === person.id &&
                    person.price !== undefined &&
                    person.card?.state === "on_file" ? (
                    <ChargeConfirm
                      who={person.shop || person.email}
                      price={person.price}
                      busy={adding !== null}
                      onCharge={() => void chargeOne(person, person.price!)}
                      onCancel={() => setCharging(null)}
                    />
                  ) : confirming === person.id ? (
                    <>
                      <span className="people-confirm">Remove this card? It won't be charged.</span>
                      <button
                        type="button"
                        className="text-button primary"
                        disabled={adding !== null}
                        onClick={() => void takeCardOff(person)}
                      >
                        Remove
                      </button>
                      <button
                        type="button"
                        className="text-button"
                        onClick={() => setConfirming(null)}
                      >
                        Keep
                      </button>
                    </>
                  ) : (
                    <>
                      {person.price !== undefined && person.card?.state === "on_file" && (
                        <button
                          type="button"
                          className="text-button tap-area"
                          disabled={adding !== null || running}
                          onClick={() => void askToChargeOne(person)}
                        >
                          Charge {dollars(person.price)}
                        </button>
                      )}
                      {(person.card?.state === "on_file" || person.card?.state === "failed") && (
                        <button
                          type="button"
                          className="text-button"
                          disabled={adding !== null}
                          onClick={() => setConfirming(person.id)}
                        >
                          Remove card
                        </button>
                      )}
                      {person.price !== undefined && person.card?.state !== "paid" && (
                        <button
                          type="button"
                          className="text-button"
                          disabled={adding !== null}
                          onClick={() => setPricing(person.id)}
                        >
                          Change price
                        </button>
                      )}
                      <CopyPayLink email={person.email} />
                      <span className="people-free" role="group" aria-label="Free ads">
                        <button
                          type="button"
                          className="text-button tap-area people-free-step"
                          aria-label="One fewer free ad"
                          disabled={adding !== null || person.free_ads <= person.free_used}
                          onClick={() => void changeBy(person, -1)}
                        >
                          −
                        </button>
                        <span className="people-free-number">{freeAdsLine(person)}</span>
                        <button
                          type="button"
                          className="text-button tap-area people-free-step"
                          aria-label="One more free ad"
                          disabled={adding !== null}
                          onClick={() => void changeBy(person, 1)}
                        >
                          +
                        </button>
                      </span>
                    </>
                  )}
                </div>
              </li>
            ))}
          </ul>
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
