import { useEffect, useId, useRef, useState } from "react";
import type { SharedAnswerPick, SharedQuestion } from "./api";

const QUESTION = "Julian here. I made this for you. Is it good enough to post?";

const ANSWERS: readonly (readonly [SharedAnswerPick, string])[] = [
  ["yes", "Yes, I'd post it"],
  ["product_wrong", "Not yet, the product looks wrong"],
  ["not_my_style", "Not yet, it's not my style"],
  ["no_video_ads", "I don't need video ads"],
];

/** The question under a shared video (ticket #2015): one tap answers it, then an optional box
 * for words, or what a shop can do next. Change brings the four answers back. `save` keeps the answer (with `text`, the words) and
 * rejects when it couldn't. */
export function WatchQuestion({
  question,
  save,
}: {
  question: SharedQuestion;
  save: (answer: SharedAnswerPick, text?: string) => Promise<void>;
}) {
  const headingId = useId();
  const textId = useId();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [changing, setChanging] = useState(false);
  const box = useRef<HTMLElement>(null);
  const { answer, text_sent: sent, shop_link: shopLink, link_in_email: inEmail } = question;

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
    if (picked === answer && words === undefined) {
      setChanging(false);
      setFailed(false);
      return;
    }
    setBusy(true);
    setFailed(false);
    save(picked, words)
      .then(() => {
        setChanging(false);
        if (words !== undefined) setText("");
      })
      .catch(() => setFailed(true))
      .finally(() => setBusy(false));
  }

  const picking = answer === null || changing;
  const happy = answer === "yes" && !picking;
  const fixable = !picking && (answer === "product_wrong" || answer === "not_my_style");
  const chosen = ANSWERS.find(([one]) => one === answer)?.[1];
  return (
    <section
      ref={box}
      className="post-question watch-question"
      aria-labelledby={headingId}
      tabIndex={-1}
    >
      <h1 id={headingId} className="watch-question-title">
        {happy ? "It's yours. Post it anywhere." : QUESTION}
      </h1>
      {picking &&
        ANSWERS.map(([one, words]) => (
          <button
            key={one}
            type="button"
            className="watch-question-choice"
            aria-pressed={changing ? one === answer : undefined}
            disabled={busy}
            onClick={() => keep(one)}
          >
            {words}
          </button>
        ))}
      {!picking && (
        <p className="watch-question-choice watch-question-chosen">
          <span>You said: {chosen}</span>
          <button
            type="button"
            className="watch-question-change tap-area"
            onClick={() => setChanging(true)}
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
          {happy ? "Make another ad free" : "Fix it free in AdForge"}
        </a>
      )}
      {shopLink === null && inEmail && (happy || fixable) && (
        <p className="watch-question-quiet">
          To {happy ? "make another ad free" : "fix it free"}, open your own link in Julian's email.
        </p>
      )}
    </section>
  );
}
