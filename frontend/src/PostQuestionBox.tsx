import { useId, useState } from "react";
import { CloseIcon } from "./icons";
import type { PostBox, PostQuestion } from "./postQuestion";
import { QuestionLine, type AskWords } from "./QuestionLine";

const QUESTION = "Would you post this ad?";

/** What Julian says around the question on an account's first ad (ticket #2074). */
const FIRST_ASK: AskWords = {
  lead: ["Julian here. I'm building AdForge alone."],
  under: ["Be as harsh as you like.", "I truly want to understand you guys."],
};
const ASKED_AGAIN: AskWords = {
  lead: ["I read every answer myself.", "Yours would really help me."],
  under: ["One tap is enough, even if it's a no."],
};

/** The Post question under an ad's video (ticket #1774): Yes or Not yet, saved at once, then
 * an optional why and Send; or the X, which closes it for good. Only staff read the answer. */
export function PostQuestionBox({ box, question }: { box: PostBox; question: PostQuestion }) {
  const headingId = useId();
  const whyId = useId();
  const [why, setWhy] = useState("");

  if (box.sent) {
    return (
      <div className="post-question" role="group" aria-label={QUESTION} data-area="Post question">
        <p className="post-question-thanks">
          <strong>Thanks, the founder reads every answer.</strong>
        </p>
        <p className="post-question-quiet">To change this ad, tell the agent in the chat.</p>
      </div>
    );
  }

  const asks =
    box.answer === "yes"
      ? "What made it good enough?"
      : box.answer === "not_yet"
        ? "What is stopping you?"
        : null;
  const around = !box.first || box.answer !== null ? null : box.again ? ASKED_AGAIN : FIRST_ASK;
  return (
    <div
      className="post-question"
      role="group"
      aria-labelledby={headingId}
      data-area="Post question"
      data-thing={`Ad ${box.ad}`}
      data-seen="Post question"
    >
      <div className="post-question-head">
        <div className="post-question-ask">
          {around && <QuestionLine words={around.lead} />}
          <h3 id={headingId} data-first={box.first || undefined}>
            {QUESTION}
          </h3>
        </div>
        <button
          type="button"
          className="icon-button post-question-close tap-area"
          aria-label="Don't ask about this ad"
          title="Don't ask about this ad"
          onClick={() => question.close(box.ad)}
        >
          <CloseIcon size={12} />
        </button>
      </div>
      {around && <QuestionLine words={around.under} />}
      <div className="post-question-choices">
        {(
          [
            ["yes", "Yes"],
            ["not_yet", "Not yet"],
          ] as const
        ).map(([answer, words]) => (
          <button
            key={answer}
            type="button"
            className="post-question-choice tap-area"
            aria-pressed={box.answer === answer}
            onClick={() => question.pick(box.ad, answer)}
          >
            {words}
          </button>
        ))}
      </div>
      {asks && (
        <div className="post-question-why">
          <label className="post-question-quiet" htmlFor={whyId}>
            {asks}
          </label>
          <textarea
            id={whyId}
            className="post-question-text"
            rows={2}
            maxLength={2000}
            value={why}
            onChange={(event) => setWhy(event.target.value)}
          />
          <button
            type="button"
            className="post-question-send tap-area"
            onClick={() => question.send(box.ad, why)}
          >
            Send
          </button>
        </div>
      )}
    </div>
  );
}
