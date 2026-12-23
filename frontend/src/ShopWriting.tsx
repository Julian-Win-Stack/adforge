import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { ApiError } from "./api";
import { CloseIcon } from "./icons";
import {
  getWriting,
  saveWriting,
  switchAdByItself,
  switchAutomaticReply,
  writeAllAgain,
  type Boxes,
  type WritingKind,
} from "./outreachApi";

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
    about: "Sent only as a draft. Plain text, one letter to answer.",
  },
  {
    kind: "unclear_reply",
    title: "Answer to an unclear reply",
    mark: "Written per shop",
    about: "A question, a maybe, “send more information”.",
  },
];

// What code fills in for each shop, in square brackets in the words.
const FILLED_IN = ["their link", "product"];
const PLACEHOLDER = /(\[(?:their link|product)\])/gi;

/** Staff only (ticket #2019): the words and rules for each kind of email to a shop, live on
 * Save, and the switches of what AdForge does by itself. */
export function ShopWritingDialog({ onClose }: { onClose: () => void }) {
  const [saved, setSaved] = useState<Boxes | null>(null);
  const [boxes, setBoxes] = useState<Boxes | null>(null);
  const [on, setOn] = useState({ reply: false, ad: false });
  /** The drafts on To send, and how many of them are in staff's own words. */
  const [drafts, setDrafts] = useState({ waiting: 0, edited: 0 });
  const [busy, setBusy] = useState<"saving" | "switching" | "writing" | null>(null);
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
        setBoxes(found.boxes);
        setOn({ reply: found.automatic_reply_on, ad: found.ad_by_itself_on });
        setDrafts({ waiting: found.drafts_waiting, edited: found.drafts_edited });
      })
      .catch((e: unknown) => {
        if (!stale) setSaid({ error: true, words: inWords(e, "Couldn't load your words.") });
      });
    return () => {
      stale = true;
    };
  }, []);

  const changed =
    saved && boxes ? BOXES.map((one) => one.kind).filter((one) => boxes[one] !== saved[one]) : [];
  const unsaved = changed.length > 0;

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
      const { boxes: kept } = await saveWriting(
        Object.fromEntries(changed.map((kind) => [kind, boxes[kind]])),
      );
      setSaved(kept);
      // What was typed while it was saving stays.
      setBoxes((now) =>
        now
          ? (Object.fromEntries(
              BOXES.map(({ kind }) => [kind, now[kind] === boxes[kind] ? kept[kind] : now[kind]]),
            ) as Boxes)
          : kept,
      );
      setSaid({ error: false, words: "Saved. It is live." });
    } catch (e) {
      setSaid({ error: true, words: inWords(e, "Couldn't save. Try again.") });
    } finally {
      setBusy(null);
    }
  }

  async function flip(which: "reply" | "ad") {
    if (busy) return;
    setBusy("switching");
    setSaid(null);
    try {
      await (which === "reply" ? switchAutomaticReply : switchAdByItself)(!on[which]);
      setOn({ ...on, [which]: !on[which] });
    } catch (e) {
      setSaid({ error: true, words: inWords(e, "Couldn't change the switch. Try again.") });
    } finally {
      setBusy(null);
    }
  }

  async function writeAgain() {
    if (busy) return;
    const { edited } = drafts;
    const theirs = edited === 1 ? "One of them has" : `${edited} of them have`;
    if (edited > 0 && !window.confirm(`${theirs} your own changes. Write over them?`)) return;
    setBusy("writing");
    setSaid(null);
    try {
      await writeAllAgain();
      setDrafts((now) => ({ ...now, edited: 0 }));
      setSaid({ error: false, words: "Writing them again. They wait on To send." });
    } catch (e) {
      setSaid({ error: true, words: inWords(e, "Couldn't write them again. Try again.") });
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
            live.
          </p>
          {boxes ? (
            <>
              <Switch
                name="Automatic reply"
                about="A shop that clearly says yes gets the words of box 1 at once, one time. No other email goes out by itself."
                on={on.reply}
                onFlip={() => void flip("reply")}
              />
              <Switch
                name="Make the ad by itself"
                about="A shop that wants its video and hasn't started its own ad after 10 minutes gets 1 ad made for it. It waits on To send until you press Send."
                on={on.ad}
                onFlip={() => void flip("ad")}
              />
              {drafts.waiting > 0 && (
                <div className="shop-writing-again">
                  <p className="shop-writing-about">
                    {unsaved
                      ? "Save first: drafts are written with the saved text."
                      : "Changed your rules? Drafts already waiting keep their old words until you press this."}
                  </p>
                  <button
                    type="button"
                    className="text-button outlined tap-area"
                    disabled={unsaved || busy === "writing"}
                    onClick={() => void writeAgain()}
                  >
                    {drafts.waiting === 1
                      ? "Write again the draft that is waiting"
                      : `Write again the ${drafts.waiting} drafts that are waiting`}
                  </button>
                </div>
              )}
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

function Switch({
  name,
  about,
  on,
  onFlip,
}: {
  name: string;
  about: string;
  on: boolean;
  onFlip: () => void;
}) {
  const heading = useId();
  return (
    <div className="shop-writing-switch">
      <div>
        <p id={heading} className="shop-writing-switch-name">
          {name}
        </p>
        <p className="shop-writing-about">{about}</p>
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-labelledby={heading}
        className="switch tap-area"
        onClick={onFlip}
      >
        <span className="switch-track" aria-hidden="true" />
        {on ? "On" : "Off"}
      </button>
    </div>
  );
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
