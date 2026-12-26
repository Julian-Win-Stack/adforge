import { useEffect, useRef, useState } from "react";
import {
  ApiError,
  OfferRefused,
  readOffer,
  saveOffer,
  type FounderVideo,
  type Offer,
  type OfferSettings,
} from "./api";
import { FounderVideoField } from "./FounderVideoField";
import { CloseIcon } from "./icons";
import { OfferBox } from "./OfferBox";
import { fillOffer, offerLines, type OfferNumbers } from "./offerText";
import { SwitchRow } from "./SwitchRow";

type TextField = Exclude<keyof OfferSettings, "ads_a_month" | "price" | "spots" | "preview_mark">;
type Field = { name: TextField; label: string; rows?: number };

/** The form's groups of text fields, in the order a shop meets them. */
const GROUPS: { title: string; fields: Field[] }[] = [
  {
    title: "Before launch",
    fields: [
      { name: "before_founder_note", label: "Your note before launch", rows: 7 },
      { name: "before_lines", label: "Lines before launch", rows: 10 },
      { name: "before_note", label: "Quiet line before launch", rows: 3 },
      { name: "before_button", label: "Button before launch" },
      { name: "before_button_note", label: "Words beside the button before launch" },
      { name: "before_small_print", label: "Small print before launch", rows: 3 },
    ],
  },
  {
    title: "After launch",
    fields: [
      { name: "after_founder_note", label: "Your note after launch", rows: 7 },
      { name: "after_lines", label: "Lines after launch", rows: 10 },
      { name: "after_note", label: "Quiet line after launch", rows: 3 },
      { name: "after_button", label: "Button after launch" },
      { name: "after_button_note", label: "Words beside the button after launch" },
      { name: "after_small_print", label: "Small print after launch" },
    ],
  },
  {
    title: "Card saved",
    fields: [{ name: "saved_line", label: "Line once the card is saved", rows: 2 }],
  },
  {
    title: "Failed charge",
    fields: [
      { name: "failed_line", label: "Line after a failed charge", rows: 2 },
      { name: "failed_button", label: "Button after a failed charge" },
    ],
  },
  {
    title: "Emails",
    fields: [
      { name: "receipt_subject", label: "Receipt email subject" },
      { name: "receipt_body", label: "Receipt email", rows: 4 },
      { name: "failed_subject", label: "Failed charge email subject" },
      { name: "failed_body", label: "Failed charge email", rows: 3 },
    ],
  },
];

const NUMBERS: { name: "ads_a_month" | "price" | "spots"; label: string; note?: string }[] = [
  {
    name: "ads_a_month",
    label: "Ads a month",
    note: 'Shops read "unlimited". This is the limit only you see.',
  },
  { name: "price", label: "Price ($)" },
  { name: "spots", label: "Spots" },
];

function sameSettings(a: OfferSettings, b: OfferSettings): boolean {
  return (Object.keys(a) as (keyof OfferSettings)[]).every((key) => a[key] === b[key]);
}

function savedOn(iso: string): string {
  return new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

/** Staff only (spec #1544): every number and word of the founding offer and the Terms, a
 * preview of each box as a shop sees it while typing, and one Save that is live at once. */
export function OfferPage({ onClose }: { onClose: () => void }) {
  const [offer, setOffer] = useState<Offer | null>(null);
  const [draft, setDraft] = useState<OfferSettings | null>(null);
  const [video, setVideo] = useState<FounderVideo | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [problem, setProblem] = useState<{ text: string; field: string | null } | null>(null);
  const form = useRef<HTMLFormElement>(null);

  useEffect(() => {
    let stale = false;
    readOffer()
      .then((found) => {
        if (stale) return;
        setOffer(found);
        setDraft(found.settings);
      })
      .catch((e: unknown) => {
        if (!stale)
          setProblem({
            text: e instanceof ApiError ? e.message : "Couldn't load the offer.",
            field: null,
          });
      });
    return () => {
      stale = true;
    };
  }, []);

  function change<K extends keyof OfferSettings>(name: K, value: OfferSettings[K]) {
    setDraft((now) => (now ? { ...now, [name]: value } : now));
    setSaved(false);
    if (problem?.field === name) setProblem(null);
  }

  async function save() {
    if (!draft || saving) return;
    setSaving(true);
    setProblem(null);
    try {
      if (!offer) return;
      const changes = Object.fromEntries(
        (Object.keys(draft) as (keyof OfferSettings)[])
          .filter((key) => draft[key] !== offer.settings[key])
          .map((key) => [key, draft[key]]),
      ) as Partial<OfferSettings>;
      const kept = await saveOffer(changes, offer.terms_version);
      setOffer(kept);
      setDraft(kept.settings);
      setSaved(true);
    } catch (e) {
      const field = e instanceof OfferRefused ? e.field : null;
      setProblem({
        text: e instanceof ApiError ? e.message : "That didn't save. Try again.",
        field,
      });
      if (field) form.current?.querySelector<HTMLElement>(`[name="${field}"]`)?.focus();
    } finally {
      setSaving(false);
    }
  }

  const changed = offer !== null && draft !== null && !sameSettings(offer.settings, draft);
  const numbers: OfferNumbers | null =
    draft && offer
      ? { ads: draft.ads_a_month, price: draft.price, spots: draft.spots, freeAds: offer.free_ads }
      : null;
  const fill = (text: string) => (numbers ? fillOffer(text, numbers) : text);

  return (
    <main className="offer-page" aria-label="Offer">
      <header className="offer-page-head">
        <h1>Offer</h1>
        <div className="offer-page-actions">
          {saved && !changed && (
            <span className="offer-page-saved" role="status">
              Saved
            </span>
          )}
          <button
            type="submit"
            form="offer-form"
            className="text-button primary"
            disabled={!changed || saving}
          >
            {saving ? "Saving..." : "Save"}
          </button>
          <button type="button" className="icon-button" aria-label="Close" onClick={onClose}>
            <CloseIcon size={14} />
          </button>
        </div>
        {problem && (
          <p role="alert" className="offer-page-problem">
            {problem.text}
          </p>
        )}
      </header>
      {draft === null || offer === null ? (
        !problem && (
          <p className="offer-page-said" role="status">
            Getting the offer...
          </p>
        )
      ) : (
        <div className="offer-page-body">
          <form
            id="offer-form"
            ref={form}
            className="offer-form"
            onSubmit={(event) => {
              event.preventDefault();
              void save();
            }}
          >
            <p className="offer-form-hint">
              Placeholders: {"{ads}"} {"{price}"} {"{spots}"} {"{free_ads}"}
            </p>
            <p className="offer-form-hint">
              Your note: it opens the box, with its first line bold. An email address in it becomes
              a link. Left empty, the box starts at its headline.
            </p>
            <p className="offer-form-hint">
              Lines: the first line is the headline. Each other line is a row, written as bold words
              | quieter words under them.
            </p>
            <fieldset className="offer-form-group">
              <legend>Numbers</legend>
              <div className="offer-form-numbers">
                {NUMBERS.map(({ name, label, note }) => (
                  <div key={name} className="offer-form-number">
                    <label className="offer-form-field">
                      {label}
                      <input
                        type="number"
                        name={name}
                        min={1}
                        step={1}
                        value={draft[name]}
                        aria-invalid={problem?.field === name || undefined}
                        aria-describedby={note && `offer-${name}-note`}
                        onChange={(event) =>
                          change(
                            name,
                            event.target.value === ""
                              ? ("" as unknown as number)
                              : Number(event.target.value),
                          )
                        }
                      />
                    </label>
                    {note && (
                      <p id={`offer-${name}-note`} className="offer-form-hint">
                        {note}
                      </p>
                    )}
                  </div>
                ))}
              </div>
            </fieldset>
            <fieldset className="offer-form-group">
              <legend>Preview mark</legend>
              <SwitchRow
                name="Show the preview mark to people with no card"
                about={
                  'While on, their finished ads and the links you send them play with "AdForge preview" across the picture. Shops with a card always get the clean video.'
                }
                on={draft.preview_mark}
                onFlip={() => change("preview_mark", !draft.preview_mark)}
              />
            </fieldset>
            <fieldset className="offer-form-group founder-video-field">
              <legend>Your video</legend>
              <FounderVideoField onSaved={setVideo} />
            </fieldset>
            {GROUPS.map((group) => (
              <fieldset key={group.title} className="offer-form-group">
                <legend>{group.title}</legend>
                {group.fields.map(({ name, label, rows }) => (
                  <label key={name} className="offer-form-field">
                    {label}
                    {rows ? (
                      <textarea
                        name={name}
                        rows={rows}
                        value={draft[name]}
                        aria-invalid={problem?.field === name || undefined}
                        onChange={(event) => change(name, event.target.value)}
                      />
                    ) : (
                      <input
                        type="text"
                        name={name}
                        value={draft[name]}
                        aria-invalid={problem?.field === name || undefined}
                        onChange={(event) => change(name, event.target.value)}
                      />
                    )}
                  </label>
                ))}
              </fieldset>
            ))}
            <fieldset className="offer-form-group">
              <legend>Terms</legend>
              <p className="offer-form-hint">
                Version {offer.terms_version}, saved {savedOn(offer.terms_saved_at)}.{" "}
                <a href="/terms" target="_blank" rel="noreferrer">
                  Open the Terms page
                </a>
              </p>
              <label className="offer-form-field">
                Terms
                <textarea
                  name="terms"
                  className="offer-form-terms"
                  rows={24}
                  value={draft.terms}
                  aria-invalid={problem?.field === "terms" || undefined}
                  onChange={(event) => change("terms", event.target.value)}
                />
              </label>
            </fieldset>
          </form>
          <aside className="offer-preview" aria-label="Preview">
            <section className="offer-preview-item" aria-label="Before launch preview">
              <h2>Before launch</h2>
              <OfferBox
                founderNote={fill(draft.before_founder_note)}
                founderVideo={video}
                lines={offerLines(fill(draft.before_lines))}
                note={fill(draft.before_note)}
                button={fill(draft.before_button)}
                buttonNote={fill(draft.before_button_note)}
                smallPrint={fill(draft.before_small_print)}
                termsUrl="/terms"
              />
            </section>
            <section className="offer-preview-item" aria-label="Card saved preview">
              <h2>Card saved</h2>
              <p className="offer-saved-line">{fill(draft.saved_line)}</p>
            </section>
            <section className="offer-preview-item" aria-label="After launch preview">
              <h2>After launch</h2>
              <OfferBox
                founderNote={fill(draft.after_founder_note)}
                founderVideo={video}
                lines={offerLines(fill(draft.after_lines))}
                note={fill(draft.after_note)}
                button={fill(draft.after_button)}
                buttonNote={fill(draft.after_button_note)}
                smallPrint={fill(draft.after_small_print)}
                termsUrl="/terms"
              />
            </section>
            <section className="offer-preview-item" aria-label="Failed charge preview">
              <h2>Failed charge</h2>
              <OfferBox
                founderNote=""
                lines={offerLines(fill(draft.failed_line))}
                button={fill(draft.failed_button)}
                smallPrint=""
                termsUrl="/terms"
              />
            </section>
          </aside>
        </div>
      )}
    </main>
  );
}
