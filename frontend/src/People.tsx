import { useEffect, useState } from "react";
import {
  ApiError,
  cardTotals,
  changeFreeAds,
  chargePreview,
  chargeTheCards,
  listPeople,
  removeCard,
  type CardTotals,
  type ChargePreview,
  type PaymentCard,
  type Person,
} from "./api";
import { CloseIcon } from "./icons";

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
  return [`${person.ads_started} started`, `${person.ads_left} left`].join(" · ");
}

/** A row's free ads: how many it has and how many it used. */
export function freeAdsLine(person: Person): string {
  const ads = `${person.free_ads} free ad${person.free_ads === 1 ? "" : "s"}`;
  return `${ads} · ${person.free_used} used`;
}

function day(at: string): string {
  return new Date(at).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

/** A row's founding offer card in a few words (spec #1544). */
export function cardLine(card: PaymentCard): string {
  const brand = card.brand ? card.brand[0].toUpperCase() + card.brand.slice(1) : "Card";
  if (card.state === "on_file") return `Card on file · ${brand} ${card.last4} · ${day(card.at)}`;
  if (card.state === "paid") return `Paid · ${day(card.at)}`;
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

/** Staff only (spec #1535): every account that is not staff, those that asked for more ads
 * first, with what each has made and cost, and its free ads with a minus and a plus. */
export function PeopleDialog({ onClose }: { onClose: () => void }) {
  const [people, setPeople] = useState<Person[] | null>(null);
  const [adding, setAdding] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [totals, setTotals] = useState<CardTotals | null>(null);
  // The row whose Remove card waits for its confirm.
  const [confirming, setConfirming] = useState<number | null>(null);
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
        if (!stale) setError(e instanceof ApiError ? e.message : "Couldn't load People.");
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

  // While a run is going, ask until it ends, then show the rows and totals it left.
  useEffect(() => {
    if (!running) return;
    let stale = false;
    const timer = window.setInterval(() => {
      chargePreview()
        .then(async (found) => {
          if (stale || found === null || found.running) return;
          const [rows, sums] = await Promise.all([listPeople(), cardTotals()]);
          if (stale) return;
          setPeople(rows);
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
        const [rows, sums] = await Promise.all([listPeople(), cardTotals()]);
        setPeople(rows);
        setTotals(sums);
      }
      setPreview(started);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "That didn't go through. Try again.");
    } finally {
      setPressing(false);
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
        aria-label="People"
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
          <h2>People</h2>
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
        {people === null && !error && (
          <p className="invite-dialog-text" role="status">
            Getting the accounts...
          </p>
        )}
        {people !== null && people.length === 0 && (
          <p className="invite-dialog-text">No one has made an account yet.</p>
        )}
        {people !== null && people.length > 0 && (
          <ul className="people-list">
            {people.map((person) => (
              <li key={person.id} className="people-row" aria-label={person.email}>
                <div className="people-row-text">
                  <span className="people-email">{person.email}</span>
                  <span className="people-numbers">{counts(person)}</span>
                  <span className="people-numbers">
                    ${person.spent_usd} of ${person.ceiling_usd}
                    {person.paused && " · Paused"}
                  </span>
                  {person.asked_at && (
                    <span className="people-asked">{askedAgo(person.asked_at)}</span>
                  )}
                  {person.card && (
                    <span className={`people-card people-card-${person.card.state}`}>
                      {cardLine(person.card)}
                    </span>
                  )}
                  {notes[person.id] && <span className="people-numbers">{notes[person.id]}</span>}
                </div>
                <div
                  className={`people-row-actions${confirming === person.id ? " people-row-confirm" : ""}`}
                >
                  {confirming === person.id ? (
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
