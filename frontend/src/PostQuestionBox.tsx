import { useId, useState } from "react";
import { CloseIcon } from "./icons";
import type { PostBox, PostQuestion } from "./postQuestion";

const QUESTION = "Would you post this ad?";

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
  return (
    <div
      className="post-question"
      role="group"
      aria-labelledby={headingId}
      data-area="Post question"
    >
      <div className="post-question-head">
        <h3 id={headingId}>{QUESTION}</h3>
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
