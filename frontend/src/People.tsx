import { useEffect, useState } from "react";
import { addThreeAds, ApiError, listPeople, type Person } from "./api";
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
  const parts = [`${person.ads_started} started`, `${person.ads_left} left`];
  if (person.added > 0) parts.push(`${person.added} added`);
  return parts.join(" · ");
}

/** Staff only (spec #1535): every account that is not staff, those that asked for more ads
 * first, with what each has made and cost, and a button that adds 3 ads. */
export function PeopleDialog({ onClose }: { onClose: () => void }) {
  const [people, setPeople] = useState<Person[] | null>(null);
  const [adding, setAdding] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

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
    return () => {
      stale = true;
    };
  }, []);

  async function add(person: Person) {
    if (adding !== null) return;
    setAdding(person.id);
    setError(null);
    try {
      const row = await addThreeAds(person.id);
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
                </div>
                <button
                  type="button"
                  className={person.asked_at ? "text-button primary" : "text-button"}
                  disabled={adding !== null}
                  onClick={() => void add(person)}
                >
                  Add 3 ads
                </button>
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
