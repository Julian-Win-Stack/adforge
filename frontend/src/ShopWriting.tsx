import { useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError } from "./api";
import { CloseIcon } from "./icons";
import {
  getWriting,
  saveWriting,
  switchAdByItself,
  switchAutomaticFollowUps,
  switchAutomaticReply,
  type Boxes,
  type SavedWriting,
  type WritingKind,
} from "./outreachApi";
import { SwitchRow } from "./SwitchRow";

export function writingInPath(): boolean {
  return /^\/writing\/?$/.test(window.location.pathname);
}

const BOXES: { kind: WritingKind; title: string; mark: string; about: string }[] = [
  {
    kind: "automatic_reply",
    title: "Automatic reply to a “yes”",
    mark: "Sent as written",
    about: "The exact words. What you type here is what the shop gets.",
  },
  {
    kind: "video_ready",
    title: "Email with the video link",
    mark: "Written per shop",
    about:
      "Your rules and an example. AdForge writes each draft from these and from what that shop said.",
  },
  {
    kind: "follow_up",
    title: "Follow-up after 3 days of silence",
    mark: "Written per shop",
    about:
      "For the shops that don't get the automatic one. A draft that waits for your Send, with one letter to answer.",
  },
  {
    kind: "unclear_reply",
    title: "Answer to an unclear reply",
    mark: "Written per shop",
    about: "A question, a maybe, “send more information”.",
  },
  {
    kind: "asked_for",
    title: "An email you ask for",
    mark: "Written per shop",
    about: "For anything else you ask for on the Shops page.",
  },
];

const SWITCHES = {
  reply: switchAutomaticReply,
  followUp: switchAutomaticFollowUps,
  ad: switchAdByItself,
};
type Switch = keyof typeof SWITCHES;

// What code fills in for each shop, in square brackets in the words.
const FILLED_IN = ["their link", "product"];
const PLACEHOLDER = /(\[(?:their link|product)\])/gi;

/** A line to add to a box's rules, from a note about one shop. */
export type AddedRule = { kind: WritingKind; text: string };

/** The box's words with one more rule: after its last one, before its example. */
export function withRule(words: string, rule: string): string {
  const line = `- ${rule
    .trim()
    .replace(/^-\s+/, "")
    .replace(/\s*\n\s*/g, " ")}`;
  const example = words.search(/^[ \t]*examples?[ \t]*:?[ \t]*$/im);
  if (example < 0) return [words.trimEnd(), line].filter(Boolean).join("\n");
  const rules = words.slice(0, example).trimEnd();
  return `${[rules, line].filter(Boolean).join("\n")}\n\n${words.slice(example)}`;
}

/** Staff only (ticket #2019): the words and rules for each kind of email to a shop, live on
 * Save, and the switches of what AdForge does by itself. */
export function ShopWritingDialog({
  add = null,
  onClose,
}: {
  /** Opens with this line put in its box, not saved yet. */
  add?: AddedRule | null;
  onClose: () => void;
}) {
  const [saved, setSaved] = useState<Boxes | null>(null);
  const [boxes, setBoxes] = useState<Boxes | null>(null);
  const [on, setOn] = useState<Record<Switch, boolean>>({
    reply: false,
    followUp: false,
    ad: false,
  });
  /** The hours after which an email says sorry, as typed. */
  const [hours, setHours] = useState({ saved: "", typed: "" });
  const [busy, setBusy] = useState<"saving" | "switching" | null>(null);
  const [said, setSaid] = useState<{ error: boolean; words: string } | null>(null);
  const dialog = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    dialog.current?.focus();
    return () => before?.focus();
  }, []);

  useEffect(() => {
    let stale = false;
    getWriting()
      .then((found) => {
        if (stale) return;
        setSaved(found.boxes);
        setBoxes(
          add
            ? { ...found.boxes, [add.kind]: withRule(found.boxes[add.kind], add.text) }
            : found.boxes,
        );
        setHours({ saved: `${found.late_after_hours}`, typed: `${found.late_after_hours}` });
        setOn({
          reply: found.automatic_reply_on,
          followUp: found.automatic_follow_ups_on ?? false,
          ad: found.ad_by_itself_on,
        });
      })
      .catch((e: unknown) => {
        if (!stale) setSaid({ error: true, words: inWords(e, "Couldn't load your words.") });
      });
    return () => {
      stale = true;
    };
  }, [add]);

  // The line was put in a box that may be far down the page.
  const loaded = boxes !== null;
  useEffect(() => {
    if (!loaded || !add) return;
    const box = dialog.current?.querySelector<HTMLTextAreaElement>(
      `[aria-labelledby="writing-${add.kind}"] textarea`,
    );
    box?.focus({ preventScroll: true });
    box?.closest("section")?.scrollIntoView?.({ block: "center" });
  }, [loaded, add]);

  const changed =
    saved && boxes ? BOXES.map((one) => one.kind).filter((one) => boxes[one] !== saved[one]) : [];
  const newHours = hours.typed.trim() !== hours.saved;
  const unsaved = changed.length > 0 || newHours;

  useEffect(() => {
    if (!unsaved) return;
    const leaving = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", leaving);
    return () => window.removeEventListener("beforeunload", leaving);
  }, [unsaved]);

  function close() {
    if (!unsaved || window.confirm("Close without saving your changes?")) onClose();
  }

  function write(kind: WritingKind, text: string) {
    setBoxes((now) => now && { ...now, [kind]: text });
    setSaid(null);
  }

  async function save() {
    if (!boxes || !unsaved || busy) return;
    setBusy("saving");
    // Save goes grey and would drop the focus out of the dialog, and Escape with it.
    dialog.current?.focus();
    setSaid(null);
    try {
      const typed = hours.typed.trim();
      const answer = await saveWriting({
        ...(changed.length > 0 && {
          boxes: Object.fromEntries(changed.map((kind) => [kind, boxes[kind]])),
        }),
        ...(newHours && { late_after_hours: /^\d+$/.test(typed) ? Number(typed) : typed }),
      });
      const kept = answer.boxes;
      const keptHours = `${answer.late_after_hours}`;
      setSaved(kept);
      setHours((now) => ({
        saved: keptHours,
        typed: now.typed === hours.typed ? keptHours : now.typed,
      }));
      // What was typed while it was saving stays.
      setBoxes((now) =>
        now
          ? (Object.fromEntries(
              BOXES.map(({ kind }) => [kind, now[kind] === boxes[kind] ? kept[kind] : now[kind]]),
            ) as Boxes)
          : kept,
      );
      setSaid({ error: false, words: savedWords(answer) });
    } catch (e) {
      setSaid({ error: true, words: inWords(e, "Couldn't save. Try again.") });
    } finally {
      setBusy(null);
    }
  }

  async function flip(which: Switch) {
    if (busy) return;
    setBusy("switching");
    setSaid(null);
    try {
      await SWITCHES[which](!on[which]);
      setOn({ ...on, [which]: !on[which] });
    } catch (e) {
      setSaid({ error: true, words: inWords(e, "Couldn't change the switch. Try again.") });
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="dialog-backdrop" onMouseDown={close}>
      <div
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-label="How I write to shops"
        tabIndex={-1}
        className="invite-dialog shop-writing"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            close();
          }
        }}
      >
        <div className="invite-dialog-head shop-writing-head">
          <h2>How I write to shops</h2>
          <button
            type="button"
            className="text-button primary tap-area"
            disabled={!unsaved || busy === "saving"}
            onClick={() => void save()}
          >
            {busy === "saving" ? "Saving..." : "Save"}
          </button>
          <button type="button" className="icon-button tap-area" aria-label="Close" onClick={close}>
            <CloseIcon size={14} />
          </button>
        </div>
        {said && (
          <p
            role={said.error ? "alert" : "status"}
            className="shop-writing-said"
            data-error={said.error || undefined}
          >
            {said.words}
          </p>
        )}
        <div className="shop-writing-body">
          <p className="invite-dialog-text">
            Only you see this. One box per kind of email. Change the text, press Save, and it is
            live. Drafts already waiting are written again, but the ones you edited yourself.
          </p>
          {boxes ? (
            <>
              <SwitchRow
                className="shop-writing-switch"
                name="Automatic reply"
                about="A shop that clearly says yes gets the words of box 1 at once, one time."
                on={on.reply}
                onFlip={() => void flip("reply")}
              />
              <SwitchRow
                className="shop-writing-switch"
                name="Automatic follow-up"
                about="A shop that goes silent after its video gets one short email with letters to answer: 2 hours after it watches, or 3 days after your email if it doesn't. Counts for videos you email while this is on."
                on={on.followUp}
                onFlip={() => void flip("followUp")}
              />
              <SwitchRow
                className="shop-writing-switch"
                name="Make the ad by itself"
                about="A shop that wants its video and hasn't started its own ad after 10 minutes gets 1 ad made for it. It waits on To send until you press Send."
                on={on.ad}
                onFlip={() => void flip("ad")}
              />
              <label className="shop-writing-hours">
                <span>Say sorry when the shop has waited more than</span>{" "}
                <span className="shop-writing-hours-end">
                  <input
                    type="text"
                    inputMode="numeric"
                    aria-label="Hours a shop may wait before an email says sorry"
                    value={hours.typed}
                    onChange={(event) => {
                      setHours((now) => ({ ...now, typed: event.target.value }));
                      setSaid(null);
                    }}
                  />{" "}
                  hours
                </span>
              </label>
              <div className="shop-writing-boxes">
                {BOXES.map((one, i) => (
                  <section key={one.kind} aria-labelledby={`writing-${one.kind}`}>
                    <div className="shop-writing-title">
                      <span className="shop-writing-number" aria-hidden="true">
                        {i + 1}
                      </span>
                      <h3 id={`writing-${one.kind}`}>{one.title}</h3>
                      <span
                        className="shop-writing-mark"
                        data-tone={one.kind === "automatic_reply" ? "green" : "grey"}
                      >
                        {one.mark}
                      </span>
                    </div>
                    <p className="shop-writing-about">{one.about}</p>
                    <Words
                      label={one.title}
                      text={boxes[one.kind]}
                      chips={one.kind === "automatic_reply"}
                      onChange={(text) => write(one.kind, text)}
                    />
                  </section>
                ))}
              </div>
            </>
          ) : (
            !said && (
              <p className="shop-writing-about" role="status">
                Getting your words...
              </p>
            )
          )}
        </div>
      </div>
    </div>
  );
}

/** What a Save did, with the waiting drafts it reached. */
function savedWords({ written_again: again, left_edited: left }: SavedWriting): string {
  if (again + left === 0) return "Saved. It is live.";
  const said = ["Saved."];
  if (again > 0) {
    said.push(
      again === 1
        ? "1 waiting draft is being written again."
        : `${again} waiting drafts are being written again.`,
    );
  }
  if (left > 0) {
    const what = again > 0 ? `${left}` : `${left} waiting ${left === 1 ? "draft" : "drafts"}`;
    said.push(
      `${what} you edited yourself ${left === 1 ? "was" : "were"} left as ${left === 1 ? "it was" : "they were"}.`,
    );
  }
  return said.join(" ");
}

function inWords(error: unknown, otherwise: string): string {
  return error instanceof ApiError ? error.message : otherwise;
}

/** A text box as tall as its words. With `chips`, what AdForge fills in shows as chips, and can
 * be put in with a press. The words are drawn under a see-through text box, letter on letter,
 * so it types, selects and pastes as any other. */
function Words({
  label,
  text,
  chips,
  onChange,
}: {
  label: string;
  text: string;
  chips: boolean;
  onChange: (text: string) => void;
}) {
  const box = useRef<HTMLTextAreaElement>(null);

  function putIn(what: string) {
    const area = box.current;
    if (!area) return;
    const start = area.selectionStart;
    area.setRangeText(`[${what}]`, start, area.selectionEnd, "end");
    const after = area.selectionStart;
    onChange(area.value);
    window.requestAnimationFrame(() => {
      area.focus();
      area.setSelectionRange(after, after);
    });
  }

  return (
    <>
      <div className="shop-words">
        <div className="shop-words-shown" aria-hidden="true">
          {chips ? withChips(text) : text}
          {/* Holds a last empty line open, as the text box does. */}
          {"\n"}
        </div>
        <textarea
          ref={box}
          aria-label={label}
          value={text}
          onChange={(event) => onChange(event.target.value)}
        />
      </div>
      {chips && (
        <p className="shop-writing-about">
          {FILLED_IN.map((what) => (
            <button
              key={what}
              type="button"
              className="shop-words-chip tap-area"
              aria-label={`Put in ${what}`}
              title="Put it where the cursor is"
              onClick={() => putIn(what)}
            >
              {what}
            </button>
          ))}{" "}
          are filled in by AdForge for each shop. Press one to put it in.
        </p>
      )}
    </>
  );
}

function withChips(text: string): ReactNode[] {
  return text.split(PLACEHOLDER).map((part, i) =>
    i % 2 === 0 ? (
      part
    ) : (
      <span key={i} className="shop-words-chip">
        <i>[</i>
        {part.slice(1, -1)}
        <i>]</i>
      </span>
    ),
  );
}
