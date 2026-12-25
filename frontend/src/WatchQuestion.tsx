import { useEffect, useId, useRef, useState } from "react";
import type { SharedAnswerPick, SharedQuestion } from "./api";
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
 * (ticket #2072), and a tap sends the words in it along. Change brings them all back. `save`
 * keeps the answer (with `text`, the words) and rejects when it couldn't. */
export function WatchQuestion({
  question,
  downloads,
  again,
  save,
}: {
  question: SharedQuestion;
  /** The page gives the file, so a happy viewer can be told to post it. */
  downloads: boolean;
  /** They watched again without answering (ticket #2074): the words around it are others. */
  again: boolean;
  save: (answer: SharedAnswerPick, text?: string) => Promise<void>;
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

  // The control just pressed goes, so the keyboard's place moves to the box, not to the top of
  // the page.
  const step = `${answer} ${sent} ${changing}`;
  const shown = useRef(step);
  useEffect(() => {
    if (shown.current === step) return;
    shown.current = step;
    box.current?.focus({ preventScroll: true });
  }, [step]);

  function keep(picked: SharedAnswerPick, words?: string) {
    if (busy) return;
    const same = words === undefined || words.trim() === sentWords;
    if (picked === answer && same) {
      setChanging(false);
      setOpened(false);
      setFailed(false);
      return;
    }
    setBusy(true);
    setFailed(false);
    save(picked, words)
      .then(() => {
        setChanging(false);
        setOpened(false);
        if (words !== undefined) setText("");
      })
      .catch(() => setFailed(true))
      .finally(() => setBusy(false));
  }

  const picking = answer === null || changing;
  const around = answer !== null ? null : again ? ASKED_AGAIN : FIRST_ASK;
  const happy = answer === "yes" && !picking;
  const own = answer === "own_words";
  const fixable = !picking && (answer === "product_wrong" || answer === "not_my_style" || own);
  // Their own words may mean yes or no, so what follows them doesn't say "fix".
  const next = own ? "Change it free" : "Fix it free";
  const chosen = own ? `“${sentWords}”` : ANSWERS.find(([one]) => one === answer)?.[1];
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
          : downloads
            ? "It's yours. Post it anywhere."
            : "Thank you for your feedback!"}
      </h1>
      {around && <QuestionLine words={around.under} />}
      {picking &&
        ANSWERS.map(([one, words]) => (
          <button
            key={one}
            type="button"
            className="watch-question-choice"
            aria-pressed={changing ? one === answer : undefined}
            disabled={busy}
            onClick={() => keep(one, ownWords.trim() ? ownWords : undefined)}
          >
            {words}
          </button>
        ))}
      {picking && (
        <form
          className="watch-question-own"
          onSubmit={(event) => {
            event.preventDefault();
            if (ownWords.trim()) keep("own_words", ownWords);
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
            onChange={(event) => setOwnWords(event.target.value)}
          />
          {ownOpen && (
            <button
              type="submit"
              className="post-question-send tap-area"
              disabled={busy || !ownWords.trim()}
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
            }}
          >
            Change
          </button>
        </p>
      )}
      {happy && (
        <p className="watch-question-quiet">
          Want one for another product? You paste a product link and it makes the ad.
        </p>
      )}
      {!picking && !happy && (
        <>
          {sentWords && !own && (
            <p className="watch-question-quiet watch-question-said">“{sentWords}”</p>
          )}
          {sent ? (
            <p className="watch-question-quiet">Sent. Thank you!</p>
          ) : (
            <form
              className="post-question-why"
              onSubmit={(event) => {
                event.preventDefault();
                if (text.trim()) keep(answer!, text);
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
                onChange={(event) => setText(event.target.value)}
              />
              <button
                type="submit"
                className="post-question-send tap-area"
                disabled={busy || !text.trim()}
              >
                Send
              </button>
            </form>
          )}
        </>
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
