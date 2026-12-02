import { useId, useState, type FormEvent, type ReactNode } from "react";
import { ApiError, type CardQuestion, type PlanCard, type PlanCardAnswer } from "./api";

/** The Ideas card accepts several ideas, a typed idea, or the agent's pick. Historical
 * Plan cards can still take a single pick. */
export function PlanCardView({
  card,
  state,
  answer,
  onAnswer,
}: {
  card: PlanCard;
  /** How the card stands as the chat sees it, which may be newer than `card.state`. */
  state: PlanCard["state"];
  /** What was chosen once answered (`PlanCard.answer`), or null. */
  answer: PlanCard["answer"];
  onAnswer: (answer: PlanCardAnswer) => Promise<void>;
}) {
  const [chosen, setChosen] = useState<Record<string, number>>(() =>
    Object.fromEntries(
      card.questions.filter((question) => question.key !== "plan").map((q) => [q.key, q.pick]),
    ),
  );
  const [idea, setIdea] = useState("");
  const modern = card.buy !== undefined;
  const [selectedIdeas, setSelectedIdeas] = useState<number[]>(() =>
    card.questions.filter((question) => question.key === "plan").map((question) => question.pick),
  );
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const closed = state !== "open" || sending;
  const shownChoices = (key: string): number[] => {
    if (key === "plan" && !answer) return selectedIdeas;
    const index = answer ? answer[key] : chosen[key];
    return typeof index === "number" ? [index] : Array.isArray(index) ? index : [];
  };
  const shownIdea = answer ? String(answer.idea ?? "") : idea;
  const ready = selectedIdeas.length > 0 || idea.trim() !== "";
  const make = shownChoices("plan").length > 1 ? "Make these ads" : "Make this ad";
  const allIdeas = card.questions.find((question) => question.key === "plan")?.choices ?? [];

  function typeIdea(text: string) {
    setIdea(text);
    if (text.trim()) setSelectedIdeas([]);
  }

  function choose(key: string, index: number) {
    if (key === "plan") {
      setIdea("");
      setSelectedIdeas((was) =>
        modern ? (was.includes(index) ? was.filter((i) => i !== index) : [...was, index]) : [index],
      );
    } else {
      setChosen((was) => ({ ...was, [key]: index }));
    }
  }

  async function send(sent: PlanCardAnswer) {
    setSending(true);
    setProblem(null);
    try {
      await onAnswer(sent);
    } catch (error) {
      setProblem(error instanceof ApiError ? error.message : "That didn't go through. Try again.");
      setSending(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    if (selectedIdeas.length === 0) {
      send({ choices: chosen, idea: idea.trim() });
    } else if (modern) {
      send({ choices: chosen, ideas: selectedIdeas });
    } else {
      send({ choices: { ...chosen, plan: selectedIdeas[0] } });
    }
  }

  return (
    <form
      className={`plan-card${state === "replaced" ? " replaced" : ""}`}
      aria-label={modern ? "Ideas card" : "Plan card"}
      onSubmit={submit}
    >
      <p className="plan-card-opening" data-passage-text={card.opening}>
        {card.opening}
      </p>
      {card.buy && (
        <p className="plan-card-context" data-passage-text={card.buy}>
          {card.buy}
        </p>
      )}
      {card.pick_why && (
        <p className="plan-card-context" data-passage-text={card.pick_why}>
          {card.pick_why}
        </p>
      )}
      {card.questions.map((question) => (
        <Question
          key={question.key}
          question={question}
          chosen={shownChoices(question.key)}
          multiple={modern && question.key === "plan"}
          disabled={closed}
          onChoose={(index) => choose(question.key, index)}
          after={
            question.key === "plan" && (
              <textarea
                className="plan-card-idea"
                aria-label="Or tell me what you'd rather have"
                placeholder="Or tell me what you'd rather have…"
                rows={2}
                value={shownIdea}
                disabled={closed}
                onChange={(event) => typeIdea(event.target.value)}
              />
            )
          }
        />
      ))}
      {card.longer && <p className="plan-card-longer">{card.longer}</p>}
      {problem && (
        <p role="alert" className="plan-card-problem">
          {problem}
        </p>
      )}
      {state === "open" ? (
        <div className="plan-card-buttons">
          <button type="button" disabled={closed} onClick={() => send({ use_picks: true })}>
            Use the agent's picks
          </button>
          {modern && allIdeas.length === 3 && (
            <button
              type="button"
              disabled={closed}
              onClick={() => send({ choices: chosen, ideas: allIdeas.map((_, index) => index) })}
            >
              Do all 3
            </button>
          )}
          <button type="submit" className="go" disabled={closed || !ready}>
            {make}
          </button>
        </div>
      ) : (
        <div className="plan-card-buttons">
          <span className="plan-card-state">{state === "answered" ? "Answered" : "Replaced"}</span>
          <button type="submit" className="go" disabled>
            {make}
          </button>
        </div>
      )}
    </form>
  );
}

function Question({
  question,
  chosen,
  multiple,
  disabled,
  onChoose,
  after,
}: {
  question: CardQuestion;
  chosen: number[];
  multiple: boolean;
  disabled: boolean;
  onChoose: (index: number) => void;
  /** What follows its choices, such as the box for the shop owner's own idea. */
  after?: ReactNode;
}) {
  const name = useId();
  return (
    <fieldset className="plan-card-question" disabled={disabled}>
      <legend id={`${name}-asks`} data-passage-text={question.asks}>
        {question.asks}
      </legend>
      <div
        role={multiple ? "group" : "radiogroup"}
        aria-labelledby={`${name}-asks`}
        className={question.key === "plan" ? "plan-card-plans" : "plan-card-chips"}
      >
        {question.choices.map((choice, index) => {
          const pick = index === question.pick && (
            <span className="plan-card-pick">Agent's pick</span>
          );
          const input = (
            <input
              type={multiple ? "checkbox" : "radio"}
              name={name}
              checked={chosen.includes(index)}
              disabled={disabled}
              onChange={() => onChoose(index)}
            />
          );
          if (typeof choice === "string") {
            return (
              <label key={index} className="plan-card-chip">
                {input}
                <span data-passage-text={choice}>{choice}</span>
                {pick}
              </label>
            );
          }
          return (
            <label key={index} className="plan-card-plan">
              {input}
              <span className="plan-card-plan-head">
                <span className="plan-card-style">
                  {"kind" in choice ? (
                    <span data-passage-text={choice.kind}>{choice.kind}</span>
                  ) : (
                    choice.style
                  )}{" "}
                  · {choice.seconds} s
                </span>
                {pick}
              </span>
              <b>
                “<span data-passage-text={choice.title}>{choice.title}</span>”
              </b>
              <span className="plan-card-line">
                Built on: <span data-passage-text={choice.built_on}>{choice.built_on}</span>
              </span>
              <span className="plan-card-line" data-passage-text={choice.opens}>
                {choice.opens}
              </span>
              {"why" in choice && (
                <span className="plan-card-line" data-passage-text={choice.why}>
                  {choice.why}
                </span>
              )}
            </label>
          );
        })}
      </div>
      {after}
    </fieldset>
  );
}
