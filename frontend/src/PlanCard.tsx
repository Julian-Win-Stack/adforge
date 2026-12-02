import { useId, useState, type FormEvent, type MouseEvent } from "react";
import {
  ApiError,
  type CardPlan,
  type CardQuestion,
  type PlanCard,
  type PlanCardAnswer,
} from "./api";

/** A pointer release when selecting words is for Reply, not for choosing an idea. */
function selectedWords(event: MouseEvent<HTMLElement>) {
  const selection = window.getSelection();
  return (
    event.detail > 0 &&
    selection &&
    !selection.isCollapsed &&
    selection.containsNode(event.currentTarget, true)
  );
}

export function PlanCardView({
  card,
  state,
  answer,
  onAnswer,
}: {
  card: PlanCard;
  /** How the card stands as the chat sees it, which may be newer than `card.state`. */
  state: PlanCard["state"];
  answer: PlanCard["answer"];
  onAnswer: (answer: PlanCardAnswer) => Promise<void>;
}) {
  const label = useId();
  const plans = card.questions.find((question) => question.key === "plan");
  const questions = card.questions.filter((question) => question.key !== "plan");
  const [chosen, setChosen] = useState<Record<string, number>>(() =>
    Object.fromEntries(questions.map(({ key, pick }) => [key, pick])),
  );
  const [idea, setIdea] = useState("");
  const modern = card.buy !== undefined;
  const [selectedIdeas, setSelectedIdeas] = useState<number[]>(() => (plans ? [plans.pick] : []));
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);
  const readOnly = state !== "open";
  const savedPlan = answer?.plan;
  const savedIdeas = Array.isArray(savedPlan)
    ? savedPlan
    : typeof savedPlan === "number"
      ? [savedPlan]
      : [];
  const savedIdea = typeof answer?.idea === "string" ? answer.idea : "";
  const summary =
    savedIdea ||
    savedIdeas
      .map((index) => plans?.choices[index]?.title)
      .filter(Boolean)
      .join(" · ");
  const ready = selectedIdeas.length > 0 || idea.trim() !== "";
  const make = selectedIdeas.length > 1 ? `Make ${selectedIdeas.length} ads` : "Make this ad";

  function chooseIdea(index: number) {
    setIdea("");
    setSelectedIdeas((was) =>
      modern ? (was.includes(index) ? was.filter((i) => i !== index) : [...was, index]) : [index],
    );
  }

  async function send(sent: PlanCardAnswer) {
    if (sending || readOnly) return;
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
      void send({ choices: chosen, idea: idea.trim() });
    } else if (modern) {
      void send({ choices: chosen, ideas: selectedIdeas });
    } else {
      void send({ choices: { ...chosen, plan: selectedIdeas[0] } });
    }
  }

  return (
    <div className="plan-card">
      {readOnly && (
        <button
          type="button"
          className={state === "replaced" ? "plan-card-replaced" : "plan-card-summary"}
          aria-expanded={expanded}
          aria-controls={label}
          onClick={() => setExpanded((was) => !was)}
        >
          {state === "replaced" ? (
            "Replaced by a newer card"
          ) : (
            <>
              <span className="plan-card-summary-check" aria-hidden="true">
                ✓
              </span>
              {summary ? (
                <>
                  You chose <strong>{summary}</strong>
                </>
              ) : (
                "Answered in the chat"
              )}
            </>
          )}
        </button>
      )}
      <form
        id={label}
        className="plan-card-form"
        hidden={readOnly && !expanded}
        aria-label={modern ? "Ideas card" : "Plan card"}
        onSubmit={submit}
      >
        <p className="prose plan-card-opening" data-passage-text={card.opening}>
          {card.opening}
        </p>
        {(card.buy || card.pick_why) && (
          <p className="plan-card-context">
            {card.buy && <span data-passage-text={card.buy}>{card.buy}</span>}
            {card.buy && card.pick_why && " "}
            {card.pick_why && <span data-passage-text={card.pick_why}>{card.pick_why}</span>}
          </p>
        )}
        {plans && (
          <>
            <div className="plan-card-plans" role="group" aria-label={plans.asks}>
              {plans.choices.map((choice, index) => (
                <IdeaRow
                  key={index}
                  choice={choice}
                  picked={(state === "answered" ? savedIdeas : selectedIdeas).includes(index)}
                  recommended={index === plans.pick}
                  readOnly={readOnly}
                  disabled={sending}
                  onChoose={() => chooseIdea(index)}
                />
              ))}
            </div>
            {readOnly ? (
              savedIdea && <p className="plan-card-idea plan-card-saved-idea">{savedIdea}</p>
            ) : (
              <textarea
                className="plan-card-idea"
                aria-label="Or describe your own idea"
                placeholder="Or describe your own idea..."
                rows={1}
                value={idea}
                disabled={sending}
                onChange={(event) => {
                  const text = event.target.value;
                  setIdea(text);
                  if (text) setSelectedIdeas([]);
                }}
              />
            )}
          </>
        )}
        {questions.map((question) => (
          <Question
            key={question.key}
            question={question}
            chosen={state === "answered" ? answer?.[question.key] : chosen[question.key]}
            readOnly={readOnly}
            disabled={sending}
            onChoose={(index) => setChosen((was) => ({ ...was, [question.key]: index }))}
          />
        ))}
        {card.longer && <p className="plan-card-longer">{card.longer}</p>}
        {!readOnly && (
          <>
            {problem && (
              <p role="alert" className="plan-card-problem">
                {problem}
              </p>
            )}
            <div className="plan-card-buttons">
              {modern && plans?.choices.length === 3 && (
                <button
                  type="button"
                  className="plan-card-all"
                  disabled={sending}
                  onClick={() =>
                    void send({ choices: chosen, ideas: plans.choices.map((_, index) => index) })
                  }
                >
                  Make all 3
                </button>
              )}
              <button type="submit" className="plan-card-go" disabled={sending || !ready}>
                {make}
              </button>
            </div>
          </>
        )}
      </form>
    </div>
  );
}

function IdeaRow({
  choice,
  picked,
  recommended,
  readOnly,
  disabled,
  onChoose,
}: {
  choice: CardPlan;
  picked: boolean;
  recommended: boolean;
  readOnly: boolean;
  disabled: boolean;
  onChoose: () => void;
}) {
  const why = "why" in choice ? choice.why : "";
  const content = (
    <>
      <span className="plan-card-tick" aria-hidden="true">
        {picked && "✓"}
      </span>
      <span className="plan-card-plan-body">
        <span className="plan-card-plan-head">
          <span className="plan-card-title" data-passage-text={choice.title}>
            {choice.title}
          </span>
          {recommended && <span className="plan-card-pick">Agent's pick</span>}
          <span className="plan-card-style">
            {"kind" in choice ? (
              <span data-passage-text={choice.kind}>{choice.kind}</span>
            ) : (
              choice.style
            )}{" "}
            · {choice.seconds} s
          </span>
        </span>
        <span className="plan-card-opens" data-passage-text={choice.opens}>
          {choice.opens}
        </span>
        <span className="plan-card-detail">
          Built on <span data-passage-text={choice.built_on}>{choice.built_on}</span>
          {why && (
            <>
              {" "}
              <span data-passage-text={why}>{why}</span>
            </>
          )}
        </span>
        {"kind" in choice && choice.different_from_video?.trim() && (
          <span className="plan-card-difference">
            <strong>Different from your video</strong>
            <span data-passage-text={choice.different_from_video}>
              {choice.different_from_video}
            </span>
          </span>
        )}
      </span>
    </>
  );
  return readOnly ? (
    <div className="plan-card-plan" data-picked={picked}>
      {content}
    </div>
  ) : (
    <button
      type="button"
      className="plan-card-plan"
      data-picked={picked}
      aria-label={choice.title}
      aria-pressed={picked}
      disabled={disabled}
      onClick={(event) => {
        if (!selectedWords(event)) onChoose();
      }}
    >
      {content}
    </button>
  );
}

function Question({
  question,
  chosen,
  readOnly,
  disabled,
  onChoose,
}: {
  question: Exclude<CardQuestion, { key: "plan" }>;
  chosen: NonNullable<PlanCard["answer"]>[string] | undefined;
  readOnly: boolean;
  disabled: boolean;
  onChoose: (index: number) => void;
}) {
  const name = useId();
  return (
    <fieldset className="plan-card-question" disabled={disabled}>
      <legend id={name} data-passage-text={question.asks}>
        {question.asks}
      </legend>
      <div
        role={readOnly ? undefined : "radiogroup"}
        aria-labelledby={readOnly ? undefined : name}
        className="plan-card-chips"
      >
        {question.choices.map((choice, index) => {
          const content = (
            <>
              <span data-passage-text={choice}>{choice}</span>
              {index === question.pick && <span className="plan-card-pick">Agent's pick</span>}
            </>
          );
          return readOnly ? (
            <span key={index} className="plan-card-chip" data-picked={index === chosen}>
              {content}
            </span>
          ) : (
            <label
              key={index}
              className="plan-card-chip"
              data-picked={index === chosen}
              onClick={(event) => {
                if (selectedWords(event)) event.preventDefault();
              }}
            >
              <input
                type="radio"
                name={name}
                checked={index === chosen}
                onChange={() => onChoose(index)}
              />
              {content}
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}
