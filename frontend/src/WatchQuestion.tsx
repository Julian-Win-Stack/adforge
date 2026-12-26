import { useEffect, useId, useRef, useState } from "react";
import type { SharedAnswerPick, SharedQuestion, WrittenIn } from "./api";
import type { BoxStep } from "./pageSeen";
import { QuestionLine, type AskWords } from "./QuestionLine";

const QUESTION = "Is it good enough to post?";

const FIRST_ASK: AskWords = {
  lead: ["Julian here. I built this alone and made this for you."],
  under: ["Be as harsh as you like.", "I truly want to understand you guys."],
};
const ASKED_AGAIN: AskWords = {
  lead: ["Julian here again.", "Your answer would mean a lot to me."],
  under: ["One tap is enough, even a harsh one."],
};

const ANSWERS: readonly (readonly [SharedAnswerPick, string])[] = [
  ["yes", "Yes, I'd post it"],
  ["product_wrong", "Not yet, the product looks wrong"],
  ["not_my_style", "Not yet, it's not my style"],
  ["no_video_ads", "I don't need video ads"],
];

/** The question under a shared video (ticket #2015): one tap answers it, then an optional box
 * for words, or what a shop can do next. A row under the four answers takes words with no tap
 * (ticket #2072), and a tap sends the words in it along. Change brings them all back, and a
 * press on the lit answer takes it off (ticket #2112): what is lit plus what is written is exactly
 * what staff get. `save` keeps the answer, or none (with `text`, the words, written in `box`), and
 * rejects when it couldn't. */
export function WatchQuestion({
  question,
  downloads,
  again,
  save,
  onWrite,
  onStep,
}: {
  question: SharedQuestion;
  /** The page gives the file, so a happy viewer can be told to post it. */
  downloads: boolean;
  /** They watched again without answering (ticket #2074): the words around it are others. */
  again: boolean;
  save: (answer: SharedAnswerPick | null, text?: string, box?: WrittenIn) => Promise<void>;
  onWrite: (box: WrittenIn) => void;
  onStep: (step: BoxStep) => void;
}) {
  const headingId = useId();
  const textId = useId();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [changing, setChanging] = useState(false);
  const box = useRef<HTMLElement>(null);
  const {
    answer,
    text_sent: sent,
    own_words: sentWords,
    shop_link: shopLink,
    link_in_email: inEmail,
  } = question;
  const [ownWords, setOwnWords] = useState(sentWords);
  // Stays open once pressed: closing it on blur would move the answers from under a tap.
  const [opened, setOpened] = useState(false);
  // The box after an answer was pressed into.
  const [touched, setTouched] = useState(false);

  // The control just pressed goes, so the keyboard's place moves to the box, not to the top of
  // the page.
  const step = `${answer} ${sent} ${changing}`;
  const shown = useRef(step);
  useEffect(() => {
    if (shown.current === step) return;
    shown.current = step;
    // An answer taken off leaves the list open, and they may be writing in it by now.
    if (box.current?.contains(document.activeElement)) return;
    box.current?.focus({ preventScroll: true });
  }, [step]);

  function close() {
    setChanging(false);
    setOpened(false);
    setTouched(false);
  }

  function send(picked: SharedAnswerPick | null, words: string | undefined, from: WrittenIn) {
    setBusy(true);
    setFailed(false);
    return save(picked, words, words === undefined ? undefined : from)
      .catch((error: unknown) => {
        setFailed(true);
        throw error;
      })
      .finally(() => setBusy(false));
  }

  function keep(picked: SharedAnswerPick, words: string | undefined, from: WrittenIn) {
    if (busy) return;
    const same = words === undefined || words.trim() === sentWords;
    if (picked === answer && same) {
      close();
      setFailed(false);
      return;
    }
    send(picked, words, from).then(
      () => {
        close();
        if (words !== undefined) setText("");
      },
      () => undefined,
    );
  }

  /** Turns the lit answer off: the words in the row are left as the answer, or none is. The
   * answers stay open for another. */
  function takeOff() {
    if (busy) return;
    const left = ownWords.trim() ? ownWords : undefined;
    send(left === undefined ? null : "own_words", left, "own_words").catch(() => undefined);
  }

  /** Sends what is lit and written. An emptied row takes back the words sent before: the lit
   * answer stays without them, and with none lit no answer is left. */
  function sendRow() {
    if (busy || !sendable) return;
    if (lit !== null || ownWords.trim()) keep(lit ?? "own_words", ownWords.trim(), "own_words");
    else
      send(null, undefined, "own_words").then(
        () => {
          close();
          // A space left in the row would hide its hint.
          setOwnWords("");
        },
        () => undefined,
      );
  }

  const picking = answer === null || changing;
  const around = answer !== null ? null : again ? ASKED_AGAIN : FIRST_ASK;
  const happy = answer === "yes" && !picking;
  const own = answer === "own_words";
  const lit = changing && !own ? answer : null;
  const fixable = !picking && (answer === "product_wrong" || answer === "not_my_style" || own);
  // Their own words may mean yes or no, so what follows them doesn't say "fix".
  const next = own ? "Change it free" : "Fix it free";
  const chosen = own ? `“${sentWords}”` : ANSWERS.find(([one]) => one === answer)?.[1];
  const thanked = happy && !downloads;
  const sendable = ownWords.trim() !== "" || sentWords !== "";
  const ownOpen = opened || ownWords.trim() !== "";
  return (
    <section
      ref={box}
      className="post-question watch-question"
      aria-labelledby={headingId}
      tabIndex={-1}
    >
      {around && <QuestionLine words={around.lead} />}
      <h1 id={headingId} className="watch-question-title">
        {!happy
          ? QUESTION
          : thanked
            ? "Thank you for your feedback!"
            : "It's yours. Post it anywhere."}
      </h1>
      {around && <QuestionLine words={around.under} />}
      {picking &&
        ANSWERS.map(([one, words]) => (
          <button
            key={one}
            type="button"
            className="watch-question-choice"
            aria-pressed={changing ? one === lit : undefined}
            disabled={busy}
            onClick={() =>
              one === lit
                ? takeOff()
                : keep(one, ownWords.trim() ? ownWords : undefined, "own_words")
            }
          >
            {words}
          </button>
        ))}
      {picking && (
        <form
          className="watch-question-own"
          onSubmit={(event) => {
            event.preventDefault();
            sendRow();
          }}
        >
          <textarea
            className="watch-question-own-text"
            aria-label="Or tell me in your own words"
            placeholder="Or tell me in your own words…"
            rows={ownOpen ? 3 : 1}
            maxLength={2000}
            readOnly={busy}
            value={ownWords}
            onFocus={() => setOpened(true)}
            onChange={(event) => {
              setOwnWords(event.target.value);
              onWrite("own_words");
            }}
          />
          {ownOpen && (
            <button
              type="submit"
              className="post-question-send tap-area"
              disabled={busy || !sendable}
            >
              Send
            </button>
          )}
        </form>
      )}
      {!picking && (
        <p className="watch-question-choice watch-question-chosen">
          <span className="watch-question-said">You said: {chosen}</span>
          <button
            type="button"
            className="watch-question-change tap-area"
            onClick={() => {
              setOwnWords(sentWords);
              setChanging(true);
              onStep("change");
            }}
          >
            Change
          </button>
        </p>
      )}
      {!picking && (
        <p className="watch-question-sent">✓ Sent to Julian.{!thanked && " Thank you!"}</p>
      )}
      {!picking && sentWords && !own && (
        <p className="watch-question-quiet watch-question-said">“{sentWords}”</p>
      )}
      {happy && (
        <p className="watch-question-quiet">
          Want one for another product? You paste a product link and it makes the ad.
        </p>
      )}
      {!picking && !happy && !sent && (
        <form
          className="post-question-why"
          onSubmit={(event) => {
            event.preventDefault();
            if (text.trim()) keep(answer!, text, "follow_up");
          }}
        >
          <label className="watch-question-quiet" htmlFor={textId}>
            {answer === "no_video_ads"
              ? "What do you use for ads today?"
              : "What should change? (optional)"}
          </label>
          <textarea
            id={textId}
            className="post-question-text"
            rows={2}
            maxLength={2000}
            value={text}
            onFocus={() => setTouched(true)}
            onChange={(event) => {
              setText(event.target.value);
              onWrite("follow_up");
            }}
          />
          {(touched || text.trim() !== "") && (
            <button
              type="submit"
              className="post-question-send tap-area"
              disabled={busy || !text.trim()}
            >
              Send
            </button>
          )}
        </form>
      )}
      {failed && (
        <p className="watch-question-quiet" role="alert">
          Couldn't save that. Please try again.
        </p>
      )}
      {shopLink !== null && (happy || fixable) && (
        <a
          className={`${happy ? "watch-download" : "watch-question-fix"} watch-question-next tap-area`}
          href={shopLink}
          onClick={() => onStep(happy ? "make_another" : own ? "change_free" : "fix_free")}
        >
          {happy ? "Make another ad free" : `${next} in AdForge`}
        </a>
      )}
      {shopLink === null && inEmail && (happy || fixable) && (
        <p className="watch-question-quiet">
          To {happy ? "make another ad free" : next.toLowerCase()}, open your own link in Julian's
          email.
        </p>
      )}
    </section>
  );
}
