import {
  useEffect,
  useEffectEvent,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
  type MouseEvent,
} from "react";
import { AgentProse } from "./AgentProse";
import {
  ApiError,
  LimitReachedError,
  type CardPlan,
  type CardState,
  type CardQuestion,
  type Message,
  type PlanCard,
  type PlanCardAnswer,
  type PlanCardChanges,
  type PlanCardDraft,
  type FreeAdsLimit,
} from "./api";
import { QUESTION_SHOWN } from "./follow";
import { LimitStop, stopped } from "./FreeAdsStop";
import { CheckIcon, ChevronIcon } from "./icons";
import { useUnsentWork } from "./newVersion";
import { PickedWords } from "./Passages";
import { PHOTO_TYPES } from "./photos";
import { enterActs } from "./enterKey";

type OtherQuestion = Exclude<CardQuestion, { key: "plan" }>;

/** A pointer release when selecting words is for Reply, not for choosing an idea. */
function selectedWords(event: MouseEvent<HTMLElement>) {
  const selection = window.getSelection();
  return (
    event.detail > 0 &&
    selection &&
    !selection.isCollapsed &&
    selection.getRangeAt(0).intersectsNode(event.currentTarget)
  );
}

type LengthQuestion = Extract<CardQuestion, { key: "length" }>;

/** How far an ad may land from a set length (the server's pace.LENGTH_ALLOWANCE_SECONDS). */
const LENGTH_ALLOWANCE_SECONDS = 3;

/** How a step offering the length the idea needs shows its choices for an idea of `seconds`.
 * The idea's own length takes the place of the set length it is about, so the owner sees
 * "About 15 seconds" and "About 30 seconds" and no 15 beside a 14-second idea: from 12 to 22
 * seconds is about 15, from 23 to 33 about 30 (the server's
 * pace.set_length_near). An idea further out shows its own seconds
 * beside every set length. `stand` is the set length's index the idea's own length replaces,
 * or -1. `adds` (what 30 seconds adds to the one ad this card makes) goes under "About 30
 * seconds" only while the idea's own length shows as "About 15 seconds". */
function lengthStep(question: LengthQuestion, seconds: number, adds?: string) {
  const set = question.seconds.flatMap((length, index) =>
    length === null ? [] : [{ length, index }],
  );
  const lengths = set.map(({ length }) => length);
  const near =
    seconds >= Math.min(...lengths) - LENGTH_ALLOWANCE_SECONDS &&
    seconds <= Math.max(...lengths) + LENGTH_ALLOWANCE_SECONDS
      ? set.reduce((best, one) =>
          Math.abs(one.length - seconds) < Math.abs(best.length - seconds) ? one : best,
        )
      : undefined;
  const shown = question.seconds.map((length, index) => ({
    index,
    seconds: length ?? near?.length ?? seconds,
  }));
  return {
    stand: near?.index ?? -1,
    labels: shown.map(({ seconds }) => `About ${seconds} seconds`),
    tradeoffs: question.tradeoffs.map((tradeoff, index) =>
      question.seconds[index] === null ? (near ? question.tradeoffs[near.index] : "") : tradeoff,
    ),
    adds:
      adds && near?.length === 15 ? { index: question.seconds.indexOf(30), text: adds } : undefined,
    order: shown
      .filter(({ index }) => index !== near?.index)
      .sort((one, other) => one.seconds - other.seconds)
      .map(({ index }) => index),
  };
}

/** What the owner can still do with the ideas of the chat's newest answered Ideas card that
 * have no ad yet (spec #1634): make one with a tap, or ask for it changed first. Both post the
 * owner's own chat message. */
export type MoreIdeas = IdeasLeft & {
  onMake: (index: number) => Promise<void>;
  onChange: (index: number, words: string) => Promise<void>;
};

/** The chat's newest answered Ideas card and its ideas with no ad yet. */
export type IdeasLeft = {
  card: PlanCard;
  /** The indexes of the card's ideas with no ad yet, in card order. */
  left: number[];
};

/** What the chat does when an idea's button is tapped: posts the owner's message. */
export type IdeaAsks = {
  onMake: (card: PlanCard, index: number) => Promise<void>;
  onChange: (card: PlanCard, index: number, words: string) => Promise<void>;
};

/** The left ideas with what their buttons do. */
export function withAsks(left: IdeasLeft, asks: IdeaAsks): MoreIdeas {
  return {
    ...left,
    onMake: (index) => asks.onMake(left.card, index),
    onChange: (index, words) => asks.onChange(left.card, index, words),
  };
}

/** The ideas of the chat's newest Ideas card that have no ad yet, when that card is answered
 * and shows whole ads; null while a card is open, or when every idea has an ad. */
export function ideasLeft(
  messages: Message[],
  states: Map<number, CardState>,
  answers: Map<number, PlanCard["answer"]>,
): IdeasLeft | null {
  const card = [...messages].reverse().find((message) => message.plan_card)?.plan_card;
  if (!card || card.buy === undefined || states.get(card.id) !== "answered") return null;
  const plans = card.questions.find((question) => question.key === "plan");
  if (!plans) return null;
  const made = card.made ?? planIndexes((answers.get(card.id) ?? card.answer)?.plan);
  // An idea the owner already asked for is not offered again while the agent takes it.
  const shownAt = messages.findIndex((message) => message.plan_card?.id === card.id);
  const asked = messages.slice(shownAt + 1).flatMap((message) => {
    const number = message.role === "user" ? MAKE_IDEA.exec(message.text)?.[1] : undefined;
    return number === undefined ? [] : [Number(number) - 1];
  });
  const left = plans.choices.flatMap((choice, index) =>
    choice.shots?.length && !made.includes(index) && !asked.includes(index) ? [index] : [],
  );
  return left.length ? { card, left } : null;
}

function planIndexes(plan: unknown): number[] {
  if (Array.isArray(plan)) return plan.filter((index) => typeof index === "number");
  return typeof plan === "number" ? [plan] : [];
}

const MAKE_IDEA = /^Make idea (\d+) too: /;

/** The owner's message a tap on "Make this idea too" posts; the agent numbers ideas from 1. */
export function makeIdeaText(index: number, title: string): string {
  return `Make idea ${index + 1} too: ${title}`;
}

/** The owner's message the change box under an idea not made yet posts. */
export function changeIdeaText(index: number, title: string, words: string): string {
  return `Change idea ${index + 1} (${title}): ${words}`;
}

function moreIdeasLine(count: number): string {
  return count === 1 ? "1 more idea" : `${count} more ideas`;
}

/** The two buttons on an idea with no ad yet, for one idea row. */
function offerFor(
  more: MoreIdeas,
  index: number,
  limit: FreeAdsLimit | null,
): IdeaOffer | undefined {
  const plans = more.card.questions.find((question) => question.key === "plan");
  const title = plans?.choices[index]?.title;
  if (title === undefined || !more.left.includes(index)) return undefined;
  return {
    makeOff: limit?.paused === true,
    stop: stopped(limit) && !limit.paused ? limit : undefined,
    onMake: () => more.onMake(index),
    onChange: (words) => more.onChange(index, words),
  };
}

/** Under the Latest versions box: one line saying how many ideas of the answered card have no
 * ad yet, with "See them" opening those ideas right there, each with the same buttons as on
 * the card. */
export function OtherIdeas({
  ideas,
  asks,
  limit = null,
}: {
  ideas: IdeasLeft;
  asks: IdeaAsks;
  limit?: FreeAdsLimit | null;
}) {
  const more = withAsks(ideas, asks);
  const [open, setOpen] = useState(false);
  const listId = useId();
  const plans = more.card.questions.find((question) => question.key === "plan");
  const asksLength = more.card.questions.some((question) => question.key === "length");
  if (!plans) return null;
  return (
    <div className="other-ideas">
      <p className="other-ideas-line">
        <span>
          You have <strong>{moreIdeasLine(more.left.length)}</strong> from your card.
        </span>
        <button
          type="button"
          className="plan-card-shots-toggle tap-area"
          aria-expanded={open}
          aria-controls={listId}
          onClick={() => setOpen((was) => !was)}
        >
          See them
        </button>
      </p>
      {open && (
        <div id={listId} className="other-ideas-box" role="group" aria-label="Your other ideas">
          <p className="plan-card-question">Your other ideas</p>
          <div className="plan-card-rows">
            {more.left.map((index) => (
              <IdeaRow
                key={index}
                place={`other:${index}`}
                choice={plans.choices[index]}
                showLength={!asksLength}
                why=""
                several
                picked={false}
                recommended={false}
                readOnly
                disabled
                onChoose={() => {}}
                offer={offerFor(more, index, limit)}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

/** The Ideas card (or an older Plan card): its opening as agent text, then one filled card
 * that asks one question at a time. The ideas are the first step, each other question one
 * more; once answered it folds to one line that opens again to read. */
export function PlanCardView({
  card,
  revision = 0,
  state,
  answer,
  onAnswer,
  onChangeIdeas,
  onGiftBox,
  onHold = false,
  onDraft,
  limit = null,
  more = null,
}: {
  card: PlanCard;
  /** The enclosing chat message's latest revision from the poll. */
  revision?: number;
  /** How the card stands as the chat sees it, which may be newer than `card.state`. */
  state: CardState;
  answer: PlanCard["answer"];
  onAnswer: (answer: PlanCardAnswer) => Promise<void>;
  /** Sends notes on named ideas; the Producer rewrites only those. */
  onChangeIdeas?: (changes: PlanCardChanges) => Promise<void>;
  onGiftBox?: (photo: File | null) => Promise<PlanCard>;
  /** The agent is working on something the owner sent after this open card: it folds to one
   * line, and comes back as the owner left it. */
  onHold?: boolean;
  /** Told what the owner has done on an open Ideas card whenever it changes; nothing is sent.
   * The chat keeps the newest to save before the owner's own message goes. */
  onDraft?: (draft: PlanCardDraft) => void;
  /** What the chat's owner may still start in it under the free ad limit, or null when the
   * chat isn't limited: an open Ideas card ticks at most that many ideas. */
  limit?: FreeAdsLimit | null;
  /** On the chat's newest answered Ideas card, its ideas with no ad yet and what their buttons
   * do; null on any other card. */
  more?: MoreIdeas | null;
}) {
  const savedGiftBoxUrl = card.gift_box?.url ?? null;
  const [giftBox, setGiftBox] = useState({
    revision,
    savedUrl: savedGiftBoxUrl,
    url: savedGiftBoxUrl,
  });
  if (giftBox.revision !== revision || giftBox.savedUrl !== savedGiftBoxUrl) {
    setGiftBox({ revision, savedUrl: savedGiftBoxUrl, url: savedGiftBoxUrl });
  }
  const giftBoxUrl = giftBox.url;
  const [giftBusy, setGiftBusy] = useState(false);
  const [giftProblem, setGiftProblem] = useState<string | null>(null);
  const giftRequestRunning = useRef(false);

  async function changeGiftBox(photo: File | null) {
    if (!onGiftBox || giftRequestRunning.current) return;
    giftRequestRunning.current = true;
    setGiftBusy(true);
    setGiftProblem(null);
    try {
      const updated = await onGiftBox(photo);
      // A poll can deliver a card change while this request is in flight.
      setGiftBox((current) =>
        current.revision === revision && current.savedUrl === savedGiftBoxUrl
          ? { ...current, url: updated.gift_box?.url ?? null }
          : current,
      );
    } catch (error) {
      setGiftProblem(error instanceof ApiError ? error.message : "That photo couldn't be added.");
    } finally {
      giftRequestRunning.current = false;
      setGiftBusy(false);
    }
  }

  const label = useId();
  const plans = card.questions.find((question) => question.key === "plan");
  const questions = card.questions.filter(
    (question): question is OtherQuestion => question.key !== "plan",
  );
  const length = questions.find((question) => question.key === "length");
  const modern = card.buy !== undefined;
  // What the owner had chosen and answered on the card before this one, when they asked for
  // changes: the choices come back selected, and the answered questions are not asked again.
  const [chosen, setChosen] = useState<Record<string, number>>(() => ({
    ...Object.fromEntries(
      questions.filter(({ key }) => key !== "length").map(({ key, pick }) => [key, pick]),
    ),
    ...(modern
      ? Object.fromEntries(
          Object.entries(card.chosen ?? {}).filter(([key, index]) =>
            questions.some((question) => question.key === key && index < question.choices.length),
          ),
        )
      : {}),
  }));
  // Only an open card that came back after a change, or a whole new card that kept answers
  // to the same questions, leaves out what was answered before; a card opened to read, or a
  // card the owner's own draft was saved on, asks every question as before.
  const rewritten =
    modern && state === "open" && (plans?.choices.some((choice) => choice.changed) ?? false);
  const cameBack = rewritten || (modern && state === "open" && card.answers_kept === true);
  const kept = cameBack
    ? questions.filter((question) => card.answered?.includes(question.key)).map(({ key }) => key)
    : [];
  // "Change answers" makes the kept questions steps again.
  const [keptHidden, setKeptHidden] = useState(kept.length > 0);
  // The questions the owner answers on this card: tapped, typed under, or passed forwards.
  const [answeredHere, setAnsweredHere] = useState<string[]>([]);
  const markAnswered = (key: string) =>
    setAnsweredHere((was) => (was.includes(key) ? was : [...was, key]));
  // On a card that came back after a change, the ideas not rewritten fold to one line each.
  const [openIdeas, setOpenIdeas] = useState<number[]>([]);
  // On an Ideas card the owner's own idea is one more ad beside the ticked ones; on an older
  // Plan card it takes the place of a pick.
  const [idea, setIdea] = useState(() => (modern ? (card.own_idea ?? "") : ""));
  const [selectedIdeas, setSelectedIdeas] = useState<number[]>(() =>
    Array.isArray(card.ticked) ? card.ticked : plans ? [plans.pick] : [],
  );
  // Whether the ticks are the owner's own, not the agent's pick ticked for them: typing an
  // idea over the agent's pick alone unticks it once, so an own idea alone stays one ad.
  const [ownTicks, setOwnTicks] = useState(
    typeof card.own_ticks === "boolean" ? card.own_ticks : Array.isArray(card.ticked),
  );
  // With 1 ad left the ideas and the own-idea box are one choice (ticket #1988): whether the
  // box's words are the chosen one. Words kept after an idea was tapped are not sent.
  const [ideaChosen, setIdeaChosen] = useState(
    () => !(Array.isArray(card.ticked) && card.ticked.length > 0),
  );
  // With no ad left, Make shows the stop box instead of sending.
  const [stopShown, setStopShown] = useState(false);
  // Answers typed under questions after the ideas, by question key, in the owner's words.
  const [typed, setTyped] = useState<Record<string, string>>(() =>
    modern ? { ...(card.typed ?? {}) } : {},
  );
  const typedAnswers = Object.fromEntries(
    Object.entries(typed).filter(([, words]) => words.trim() !== ""),
  );
  const answers = Object.keys(typedAnswers).length ? { answers: typedAnswers } : {};
  // The owner's notes on ideas to change, by the idea's index; a key is an open box.
  const [notes, setNotes] = useState<Record<number, string>>({});
  const noted = Object.values(notes).some((note) => note.trim() !== "");
  const [step, setStep] = useState(0);
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);
  const readOnly = state !== "open";
  // Answers, ticks, an own idea or notes changed on an open card hold off the reload after a
  // deploy: the card's draft lives only in this tab until it is sent.
  const [startTicks] = useState(() => selectedIdeas.join());
  useUnsentWork(
    !readOnly &&
      (answeredHere.length > 0 ||
        noted ||
        selectedIdeas.join() !== startTicks ||
        idea !== (modern ? (card.own_idea ?? "") : "")),
  );
  const folded = onHold && !readOnly;
  // Folding hides the button the owner just pressed: keep their focus on the card, not lost.
  const form = useRef<HTMLFormElement>(null);
  const foldedLine = useRef<HTMLParagraphElement>(null);
  useLayoutEffect(() => {
    const focused = document.activeElement;
    if (folded && (focused === document.body || form.current?.contains(focused))) {
      foldedLine.current?.focus();
    }
  }, [folded]);
  // Moving to another question tells the thread, which brings its "Question N of M" row into
  // view (spec #1677, ticket #1678). The first question shown isn't a move.
  const head = useRef<HTMLDivElement>(null);
  const shownStep = useRef(step);
  useLayoutEffect(() => {
    if (shownStep.current === step) return;
    shownStep.current = step;
    // An answered card, opened to look back at it, doesn't move the thread.
    if (readOnly) return;
    head.current?.dispatchEvent(new Event(QUESTION_SHOWN, { bubbles: true }));
  }, [step, readOnly]);
  const answered = state === "answered";
  const savedPlan = answer?.plan;
  const savedIdeas = Array.isArray(savedPlan)
    ? savedPlan
    : typeof savedPlan === "number"
      ? [savedPlan]
      : [];
  const savedIdea = typeof answer?.idea === "string" ? answer.idea : "";
  const firstIdea = answered
    ? typeof answer?.length_idea === "number"
      ? answer.length_idea
      : savedIdeas[0]
    : selectedIdeas[0];
  const lengthIdea = plans?.choices[firstIdea ?? plans.pick];
  // A step offering "the length the idea needs" first, where an untouched step sends no
  // length; a #1151 step offers only 15 and 30 and picks the selected idea's length.
  const needed = length?.seconds.includes(null) ?? false;
  const pickedLength =
    length?.seconds.findIndex((seconds) => seconds === lengthIdea?.seconds) ?? -1;
  const lengthPick = needed || pickedLength < 0 ? length?.pick : pickedLength;
  // Under the free ad limit each ticked idea uses one ad, and so do the owner's own words.
  const counting = modern && !readOnly && limit !== null ? limit : null;
  // A paused account's card is stopped up front. With no ad left the owner may still tick
  // ideas, and the stop box drops only when they press Make (ticket #1988).
  const atStop = counting?.paused === true;
  const noneLeft = counting !== null && !atStop && counting.left === 0;
  const oneChoice = counting !== null && !atStop && counting.left === 1;
  const ideaCounts = modern && idea.trim() !== "" && (!oneChoice || ideaChosen);
  // The idea's sentence about 30 seconds is true only of that idea made alone, as written.
  const oneIdeaAsWritten = answered
    ? savedIdeas.length === 1 && !savedIdea
    : selectedIdeas.length === 1 && !ideaCounts;
  const lengthView =
    length && needed && lengthIdea
      ? lengthStep(
          length,
          lengthIdea.seconds,
          oneIdeaAsWritten ? lengthIdea.longer_adds : undefined,
        )
      : undefined;
  // A tap on the set length the idea's own length replaces shows as the idea's own length,
  // and is sent as it: no length, so the idea keeps its own.
  const { length: tapped, ...notTapped } = chosen;
  const allChoices = !length
    ? chosen
    : needed
      ? tapped === lengthView?.stand
        ? notTapped
        : chosen
      : lengthPick !== undefined
        ? { ...chosen, length: tapped ?? lengthPick }
        : chosen;
  // A typed answer takes the place of its question's tick.
  const choices = Object.fromEntries(
    Object.entries(allChoices).filter(([key]) => !(key in typedAnswers)),
  );
  const savedTyped = answered && isTyped(answer?.typed) ? answer.typed : {};
  const savedChoice = (question: OtherQuestion) => {
    const index = answer?.[question.key];
    return typeof index === "number" && !savedTyped[question.key] ? index : undefined;
  };
  // The ideas an ad was started from, by the card's answer or later in the chat.
  const made = answered && modern ? (card.made ?? savedIdeas) : [];
  const offering = answered && more !== null && more.card.id === card.id ? more : null;
  const ideasSummary = [...savedIdeas.map((index) => plans?.choices[index]?.title), savedIdea]
    .filter(Boolean)
    .join(" · ");
  const answersSummary = questions
    .map((question) => {
      if (savedTyped[question.key]) return savedTyped[question.key];
      if (question.key === "length" && lengthView) {
        const saved = savedChoice(question);
        const ownLength = typeof answer?.target_seconds === "number";
        if (saved === undefined)
          return ownLength || savedIdeas.length === 0 ? undefined : lengthView.labels[0];
        return lengthView.labels[saved];
      }
      return question.choices[savedChoice(question) ?? -1];
    })
    .filter(Boolean);
  if (
    typeof answer?.target_seconds === "number" &&
    typeof answer.length !== "number" &&
    !savedTyped.length
  ) {
    answersSummary.unshift(`${answer.target_seconds} seconds`);
  }

  // Only the questions answered on the card before are left out; one answered here stays.
  const asked = keptHidden
    ? questions.filter((question) => !kept.includes(question.key))
    : questions;
  const steps = (plans ? 1 : 0) + asked.length;
  const last = step >= steps - 1;
  const onIdeas = plans !== undefined && step === 0;
  const question = asked[plans ? step - 1 : step];
  const ready = noted || !plans || selectedIdeas.length > 0 || idea.trim() !== "";
  const choiceShown = (question: OtherQuestion) => {
    if (typedAnswers[question.key]) return undefined;
    const saved = answered ? savedChoice(question) : choices[question.key];
    if (question.key !== "length" || !needed) return saved;
    return saved === undefined || saved === lengthView?.stand ? 0 : saved;
  };
  const shownChoice = question === undefined ? undefined : choiceShown(question);
  // Each kept answer as the answered card words it: the typed words, else the choice.
  const keptSummary = questions
    .filter((question) => kept.includes(question.key))
    .map((question) => {
      if (typedAnswers[question.key]) return typedAnswers[question.key];
      const index = choiceShown(question);
      if (index === undefined) return undefined;
      return question.key === "length" && lengthView
        ? lengthView.labels[index]
        : question.choices[index];
    })
    .filter(Boolean)
    .join(" · ");
  // Only a card with a rewritten idea folds the others; a whole new card shows all in full.
  const folding = rewritten;
  const make = selectedIdeas.length > 1 ? `Make ${selectedIdeas.length} ads` : "Make this ad";
  const wanted = selectedIdeas.length + (ideaCounts ? 1 : 0);
  const full = counting !== null && counting.left >= 2 && wanted >= counting.left;
  const overLimit = counting !== null && counting.left >= 1 && wanted > counting.left;
  // On an Ideas card the box's words go with the ticks; the agent reads whether they change
  // the ticked ideas or are a new one.
  const ownIdea = ideaCounts ? { idea: idea.trim() } : {};

  // Everything the owner has done on the card so far, as "Update the ideas" sends it.
  const draft: PlanCardDraft = {
    ideas: selectedIdeas,
    ...ownIdea,
    ...answers,
    choices: chosen,
    answered: questions
      .map(({ key }) => key)
      .filter((key) => kept.includes(key) || answeredHere.includes(key) || key in typedAnswers),
    own_ticks: ownTicks,
  };
  const draftKey = JSON.stringify(draft);
  const tellDraft = useEffectEvent((latest: PlanCardDraft) => onDraft?.(latest));
  useEffect(() => {
    if (modern && !readOnly) tellDraft(JSON.parse(draftKey) as PlanCardDraft);
  }, [draftKey, modern, readOnly]);

  function chooseIdea(index: number) {
    if (oneChoice) {
      // The tick moves to the tapped idea; any words in the box stay, not chosen.
      setOwnTicks(true);
      setIdeaChosen(false);
      setSelectedIdeas([index]);
      return;
    }
    if (full && !selectedIdeas.includes(index)) return;
    if (!modern) setIdea("");
    setOwnTicks(true);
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
      // No ad left: the chat's limit changes and the stop box says so.
      if (error instanceof LimitReachedError && stopped(error.limit)) {
        setStopShown(true);
      } else {
        setProblem(
          error instanceof ApiError ? error.message : "That didn't go through. Try again.",
        );
      }
      setSending(false);
    }
  }

  /** Sends the notes, not a go: nothing is made, and the card stays as it is until the
   * Producer replaces it. */
  async function askChanges() {
    if (!onChangeIdeas || sending || readOnly) return;
    setSending(true);
    setProblem(null);
    try {
      await onChangeIdeas({
        notes: Object.fromEntries(Object.entries(notes).filter(([, note]) => note.trim() !== "")),
        ...draft,
      });
      setNotes({});
    } catch (error) {
      // A refusal by the money stop shows the stop box instead.
      if (error instanceof LimitReachedError && stopped(error.limit)) return;
      setProblem(error instanceof ApiError ? error.message : "That didn't go through. Try again.");
    } finally {
      setSending(false);
    }
  }

  /** What the main button does: send change notes, the next step, or on the last one, send
   * the card. */
  function goOn() {
    if (!ready || sending || ((atStop || overLimit) && !noted)) return;
    if (noted) {
      void askChanges();
    } else if (!last) {
      forward();
    } else if (noneLeft) {
      setStopShown(true);
    } else if (selectedIdeas.length === 0) {
      void send({ choices, idea: idea.trim(), ...(modern ? answers : {}) });
    } else if (modern) {
      void send({ choices, ideas: selectedIdeas, ...ownIdea, ...answers });
    } else {
      void send({ choices: { ...choices, plan: selectedIdeas[0] } });
    }
  }

  /** The next step; the question left is answered as it stands. */
  function forward() {
    if (question) markAnswered(question.key);
    setStep((was) => Math.min(steps - 1, was + 1));
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    goOn();
  }

  function ideaKey(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (!enterActs(event)) return;
    event.preventDefault();
    goOn();
  }

  return (
    <div className="plan-card" data-plan-card={card.id} data-area="Ideas card">
      {card.opening && <AgentProse text={card.opening} />}
      {folded && (
        <p
          ref={foldedLine}
          className="plan-card-replaced plan-card-on-hold"
          aria-live="polite"
          tabIndex={-1}
        >
          The agent is working on your message. Your ideas come back when it's done.
        </p>
      )}
      {readOnly && (
        <button
          type="button"
          className={
            state === "answered" ? "plan-card-summary tap-area" : "plan-card-replaced tap-area"
          }
          aria-expanded={expanded}
          aria-controls={label}
          onClick={() => {
            setStep(0);
            setExpanded((was) => !was);
          }}
        >
          {state === "replaced" ? (
            "Replaced by a newer card"
          ) : state === "closed" ? (
            "Closed because your ads are being made"
          ) : (
            <>
              <span className="plan-card-summary-check" aria-hidden="true">
                <CheckIcon size={12} />
              </span>
              {ideasSummary || answersSummary.length || offering ? (
                <span className="plan-card-summary-text">
                  {ideasSummary || answersSummary.length ? (
                    <>
                      You chose <strong>{ideasSummary || answersSummary.join(" · ")}</strong>
                      {ideasSummary && answersSummary.map((choice) => ` · ${choice}`).join("")}
                    </>
                  ) : (
                    "Answered in the chat"
                  )}
                  {offering && (
                    <>
                      {" · "}
                      <span className="plan-card-summary-more">
                        {`${moreIdeasLine(offering.left.length)} you can still make`}
                      </span>
                    </>
                  )}
                </span>
              ) : (
                "Answered in the chat"
              )}
            </>
          )}
        </button>
      )}
      <form
        id={label}
        className={atStop ? "plan-card-form plan-card-stopped" : "plan-card-form"}
        ref={form}
        hidden={folded || (readOnly && !expanded)}
        aria-label={modern ? "Ideas card" : "Plan card"}
        onSubmit={submit}
      >
        {steps > 1 && (
          <div className="plan-card-head" ref={head}>
            <span className="plan-card-count" aria-live="polite" aria-atomic="true">
              Question {step + 1} of {steps}
            </span>
            <div className="plan-card-progress" aria-hidden="true" data-testid="question-progress">
              {Array.from({ length: steps }, (_, index) => (
                <span key={index} className="plan-card-progress-bar" data-filled={index <= step} />
              ))}
            </div>
            <div className="plan-card-steps">
              <button
                type="button"
                className="plan-card-step plan-card-step-back tap-area"
                aria-label="Previous question"
                disabled={step === 0}
                onClick={() => setStep((was) => Math.max(0, was - 1))}
              >
                <ChevronIcon size={14} />
              </button>
              <button
                type="button"
                className="plan-card-step plan-card-step-next tap-area"
                aria-label="Next question"
                disabled={last}
                onClick={forward}
              >
                <ChevronIcon size={14} />
              </button>
            </div>
          </div>
        )}
        {onIdeas ? (
          <>
            <p className="plan-card-question">
              {modern ? "Which ideas should I make?" : "Which idea should I make?"}
            </p>
            <div
              className="plan-card-rows"
              role="group"
              aria-label={modern ? "Which ideas should I make?" : "Which idea should I make?"}
            >
              {plans.choices.map((choice, index) => (
                <IdeaRow
                  key={index}
                  place={`${plans.key}:${index}`}
                  choice={choice}
                  showLength={!length}
                  why={
                    index === plans.pick
                      ? ((choice.shots
                          ? card.pick_why
                          : card.pick_why || ("why" in choice ? choice.why : "")) ?? "")
                      : ""
                  }
                  several={modern}
                  picked={(answered ? savedIdeas : selectedIdeas).includes(index)}
                  recommended={index === plans.pick}
                  made={made.includes(index)}
                  offer={offering ? offerFor(offering, index, limit) : undefined}
                  readOnly={readOnly}
                  disabled={
                    sending ||
                    atStop ||
                    (full && !(answered ? savedIdeas : selectedIdeas).includes(index))
                  }
                  onChoose={() => chooseIdea(index)}
                  fold={
                    folding && !choice.changed
                      ? {
                          folded: !openIdeas.includes(index),
                          onToggle: () =>
                            setOpenIdeas((was) =>
                              was.includes(index)
                                ? was.filter((i) => i !== index)
                                : [...was, index],
                            ),
                        }
                      : undefined
                  }
                  note={
                    !readOnly && onChangeIdeas && choice.shots?.length
                      ? {
                          text: notes[index],
                          disabled: sending,
                          onChange: (text) =>
                            setNotes((was) => {
                              if (text !== null) return { ...was, [index]: text };
                              const rest = { ...was };
                              delete rest[index];
                              return rest;
                            }),
                        }
                      : undefined
                  }
                  giftBox={
                    choice.gift_box_ask && (!readOnly || giftBoxUrl)
                      ? {
                          url: giftBoxUrl,
                          busy: giftBusy,
                          problem: readOnly ? null : giftProblem,
                          canChange: !readOnly && !sending && onGiftBox !== undefined,
                          onChange: changeGiftBox,
                        }
                      : undefined
                  }
                />
              ))}
            </div>
            {readOnly ? (
              savedIdea && <p className="plan-card-idea plan-card-saved-idea">{savedIdea}</p>
            ) : (
              <textarea
                className={
                  oneChoice && idea.trim() && !ideaChosen
                    ? "plan-card-idea plan-card-idea-not-chosen"
                    : "plan-card-idea"
                }
                aria-label="Or describe your own idea"
                placeholder="Or describe your own idea…"
                rows={1}
                value={idea}
                disabled={sending || atStop || (full && ownTicks && !idea.trim())}
                onKeyDown={ideaKey}
                onChange={(event) => {
                  const text = event.target.value;
                  setIdea(text);
                  if (oneChoice) {
                    // Typing makes the owner's own idea the one ad.
                    if (text.trim()) {
                      setSelectedIdeas([]);
                      setIdeaChosen(true);
                      setOwnTicks(true);
                    }
                    return;
                  }
                  if (text && (!modern || !ownTicks)) setSelectedIdeas([]);
                  if (text) setOwnTicks(true);
                }}
              />
            )}
            {card.longer && <p className="plan-card-longer">{card.longer}</p>}
            {!readOnly && keptHidden && kept.length > 0 && (
              <p className="plan-card-kept">
                <span>Your answers are kept{keptSummary ? `: ${keptSummary}` : "."}</span>{" "}
                <button
                  type="button"
                  className="plan-card-change-close"
                  disabled={sending}
                  onClick={() => setKeptHidden(false)}
                >
                  Change answers
                </button>
              </p>
            )}
          </>
        ) : (
          question && (
            <Question
              question={question}
              chosen={shownChoice}
              pick={question.key === "length" ? (lengthPick ?? question.pick) : question.pick}
              why={question.key === "length" ? lengthIdea?.length_reason : undefined}
              shown={question.key === "length" ? lengthView : undefined}
              readOnly={readOnly}
              disabled={sending}
              onChoose={(index) => {
                setChosen((was) => ({ ...was, [question.key]: index }));
                setTyped((was) => ({ ...was, [question.key]: "" }));
                markAnswered(question.key);
              }}
              typed={
                modern
                  ? readOnly
                    ? savedTyped[question.key]
                    : (typed[question.key] ?? "")
                  : undefined
              }
              onType={(words) => {
                setTyped((was) => ({ ...was, [question.key]: words }));
                if (words.trim()) markAnswered(question.key);
              }}
              onEnter={goOn}
            />
          )
        )}
        {!readOnly && (
          <>
            {problem && (
              <p role="alert" className="plan-card-problem">
                {problem}
              </p>
            )}
            <div className="plan-card-foot">
              {noted ? (
                <span className="plan-card-hint">Nothing is made yet.</span>
              ) : (
                onIdeas &&
                modern && (
                  <span className="plan-card-hint">
                    {oneChoice ? "Pick one." : "Pick one or more."}
                  </span>
                )
              )}
              <button
                type="submit"
                className="plan-card-go tap-area"
                disabled={sending || !ready || ((atStop || overLimit) && !noted)}
              >
                {noted ? "Update the ideas" : last ? make : "Next"}
              </button>
            </div>
          </>
        )}
      </form>
      {counting && (atStop || (noneLeft && stopShown)) && !folded && <LimitStop limit={counting} />}
    </div>
  );
}

/** What the buttons on an idea with no ad yet do. */
type IdeaOffer = {
  /** The account is paused: "Make this idea too" is off. */
  makeOff: boolean;
  /** No ad left: "Make this idea too" drops this stop box under the idea and sends nothing. */
  stop?: FreeAdsLimit;
  onMake: () => Promise<void>;
  onChange: (words: string) => Promise<void>;
};

function IdeaRow({
  place,
  choice,
  showLength,
  why,
  several,
  picked,
  recommended,
  made = false,
  offer,
  readOnly,
  disabled,
  onChoose,
  fold,
  note: openNote,
  giftBox,
}: {
  /** The row's place on the card: its question and choice. */
  place: string;
  choice: CardPlan;
  showLength: boolean;
  /** Why the agent picked it: only on the agent's pick. */
  why: string;
  /** Whether the card takes several ideas (a square tick) or one (a round tick). */
  several: boolean;
  picked: boolean;
  recommended: boolean;
  /** An ad was started from it: a quiet "Made" by its name. */
  made?: boolean;
  /** On an answered card, an idea with no ad yet: "Change this idea" and "Make this idea
   * too". */
  offer?: IdeaOffer;
  readOnly: boolean;
  disabled: boolean;
  onChoose: () => void;
  /** On a card that came back after a change, an idea not rewritten: folded to its tick and
   * name, with a button that opens it in full. */
  fold?: { folded: boolean; onToggle: () => void };
  /** The idea's change box on an open card: its text, or undefined while closed. */
  note?: ChangeNote;
  giftBox?: GiftBox;
}) {
  const shotsListId = useId();
  const noteId = useId();
  const [shotsOpen, setShotsOpen] = useState(false);
  // An offered idea keeps its own change box: what the owner types, or undefined while closed.
  const [change, setChange] = useState<string | undefined>(undefined);
  const [offerBusy, setOfferBusy] = useState(false);
  const [offerProblem, setOfferProblem] = useState<string | null>(null);
  const [stopShown, setStopShown] = useState(false);
  async function act(run: () => Promise<void>, after?: () => void) {
    if (offerBusy) return;
    setOfferBusy(true);
    setOfferProblem(null);
    try {
      await run();
      after?.();
    } catch (error) {
      // No ad left: the chat's limit changes and the stop box drops under the idea.
      if (error instanceof LimitReachedError && stopped(error.limit)) {
        setStopShown(true);
      } else {
        setOfferProblem(
          error instanceof ApiError ? error.message : "That didn't go through. Try again.",
        );
      }
    } finally {
      setOfferBusy(false);
    }
  }
  const sendChange = () => {
    const words = change?.trim();
    if (offer && words)
      void act(
        () => offer.onChange(words),
        () => setChange(undefined),
      );
  };
  const note: ChangeNote | undefined = offer
    ? {
        text: change,
        disabled: offerBusy,
        onChange: (text) => setChange(text ?? undefined),
        onSend: sendChange,
      }
    : openNote;
  // An idea with shots tells the whole ad: its name, sentence, facts and what it sells, with
  // the shots behind a button. An older idea keeps its kind, length and first seconds.
  const wholeAd = Boolean(choice.shots?.length);
  const facts = [
    ...(choice.facts ?? []),
    ...(wholeAd && showLength && choice.facts?.length ? [`about ${choice.seconds} s`] : []),
  ].join(" · ");
  const toggle = fold && (
    <span
      className={fold.folded ? "plan-card-fold" : "plan-card-inner"}
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
    >
      <button
        type="button"
        className="plan-card-shots-toggle tap-area"
        aria-expanded={!fold.folded}
        onClick={fold.onToggle}
      >
        {fold.folded ? "Show" : "Hide"}
      </button>
    </span>
  );
  const content = fold?.folded ? (
    <>
      <span className="plan-card-tick" data-shape={several ? "square" : "round"} aria-hidden="true">
        {picked && <CheckIcon size={11} />}
      </span>
      <span className="plan-card-row-head">
        <span className="plan-card-title">{choice.title}</span>
        {recommended && <span className="plan-card-pick">Agent's pick</span>}
        {toggle}
      </span>
    </>
  ) : (
    <>
      <span className="plan-card-tick" data-shape={several ? "square" : "round"} aria-hidden="true">
        {picked && <CheckIcon size={11} />}
      </span>
      <span className="plan-card-row-head">
        <span
          className="plan-card-title"
          data-passage-text={choice.title}
          data-passage-place={`${place}:title`}
        >
          <PickedWords text={choice.title} place={`${place}:title`} inButton={!readOnly} />
        </span>
        {recommended && <span className="plan-card-pick">Agent's pick</span>}
        {choice.changed && <span className="plan-card-changed">Changed</span>}
        {made && <span className="plan-card-made">Made</span>}
      </span>
      {!wholeAd && (
        <span className="plan-card-kind">
          {"kind" in choice
            ? choice.kind.trim() && (
                <span data-passage-text={choice.kind} data-passage-place={`${place}:kind`}>
                  <PickedWords text={choice.kind} place={`${place}:kind`} inButton={!readOnly} />
                </span>
              )
            : choice.style}
          {showLength && (
            <>
              {("kind" in choice ? choice.kind.trim() : choice.style) && " · "}
              {choice.seconds} s
            </>
          )}
        </span>
      )}
      {choice.opens.trim() && (
        <span
          className="plan-card-opens"
          data-passage-text={choice.opens}
          data-passage-place={`${place}:opens`}
        >
          <PickedWords text={choice.opens} place={`${place}:opens`} inButton={!readOnly} />
        </span>
      )}
      {facts && <span className="plan-card-facts">{facts}</span>}
      {wholeAd && choice.sells?.trim() && (
        <span className="plan-card-sells">
          <span className="plan-card-sells-label">Sells:</span> {choice.sells}
        </span>
      )}
      {why && (
        <span className="plan-card-why">
          {wholeAd && <span className="plan-card-why-label">My pick:</span>}
          {wholeAd && " "}
          <span data-passage-text={why} data-passage-place={`${place}:why`}>
            <PickedWords text={why} place={`${place}:why`} inButton={!readOnly} />
          </span>
        </span>
      )}
      {wholeAd && choice.shots && (
        <>
          <span
            className="plan-card-inner"
            onClick={(event) => event.stopPropagation()}
            onKeyDown={(event) => event.stopPropagation()}
          >
            <button
              type="button"
              className="plan-card-shots-toggle tap-area"
              aria-expanded={shotsOpen}
              aria-controls={shotsListId}
              onClick={() => setShotsOpen((was) => !was)}
            >
              {shotsOpen ? "Hide the shots" : `See the ${choice.shots.length} shots`}
            </button>
            {note && note.text === undefined && (
              <button
                type="button"
                className="plan-card-shots-toggle tap-area"
                aria-expanded={false}
                aria-controls={noteId}
                disabled={note.disabled}
                onClick={() => note.onChange("")}
              >
                Change this idea
              </button>
            )}
            {offer && (
              <button
                type="button"
                className="plan-card-shots-toggle plan-card-make-too"
                disabled={offerBusy || offer.makeOff}
                onClick={() => (offer.stop ? setStopShown(true) : void act(offer.onMake))}
              >
                Make this idea too
              </button>
            )}
          </span>
          {shotsOpen && (
            <span id={shotsListId} className="plan-card-shots" role="list" aria-label="Shots">
              {choice.shots.map((shot, index) => (
                <span key={index} className="plan-card-shot" role="listitem">
                  <span className="plan-card-shot-number">{index + 1}.</span>
                  <span>{shot.shows}</span>
                </span>
              ))}
            </span>
          )}
        </>
      )}
      {"kind" in choice && choice.different_from_video?.trim() && (
        <span className="plan-card-difference">
          <strong>Different from your video</strong>{" "}
          <span
            data-passage-text={choice.different_from_video}
            data-passage-place={`${place}:different`}
          >
            <PickedWords
              text={choice.different_from_video}
              place={`${place}:different`}
              inButton={!readOnly}
            />
          </span>
        </span>
      )}
      {note && note.text !== undefined && (
        <span
          id={noteId}
          className="plan-card-change"
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          <textarea
            className="plan-card-change-box"
            aria-label="What should change in this idea?"
            placeholder="What should change in this idea?"
            rows={2}
            value={note.text}
            disabled={note.disabled}
            autoFocus
            onChange={(event) => note.onChange(event.target.value)}
            onKeyDown={(event) => {
              if (!note.onSend || !enterActs(event)) return;
              event.preventDefault();
              note.onSend();
            }}
          />
          <span className="plan-card-change-foot">
            <span className="plan-card-change-note">
              Only this idea is rewritten. The others stay word for word.
            </span>
            <span className="plan-card-change-actions">
              <button
                type="button"
                className="plan-card-change-close"
                disabled={note.disabled}
                onClick={() => note.onChange(null)}
              >
                Don't change
              </button>
              {note.onSend && (
                <button
                  type="button"
                  className="plan-card-shots-toggle tap-area"
                  disabled={note.disabled || !note.text?.trim()}
                  onClick={note.onSend}
                >
                  Send
                </button>
              )}
            </span>
          </span>
        </span>
      )}
      {offerProblem && (
        <span role="alert" className="plan-card-problem plan-card-offer-problem">
          {offerProblem}
        </span>
      )}
      {offer?.stop && stopShown && (
        <div
          className="plan-card-make-stop"
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          <LimitStop limit={offer.stop} />
        </div>
      )}
      {giftBox && <GiftBoxAsk {...giftBox} />}
      {toggle}
    </>
  );
  if ((giftBox || wholeAd || fold) && !readOnly) {
    // The file controls and the shots button are buttons themselves, so the selectable row
    // cannot be a button element.
    return (
      <div
        role="button"
        tabIndex={disabled ? -1 : 0}
        className="plan-card-row"
        data-picked={picked}
        aria-label={choice.title}
        aria-pressed={picked}
        aria-disabled={disabled}
        onClick={(event) => {
          if (!disabled && !selectedWords(event)) onChoose();
        }}
        onKeyDown={(event) => {
          if (event.target !== event.currentTarget || disabled) return;
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            onChoose();
          }
        }}
      >
        {content}
      </div>
    );
  }
  return readOnly ? (
    <div className="plan-card-row" data-picked={picked}>
      {content}
    </div>
  ) : (
    <button
      type="button"
      className="plan-card-row"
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

type ChangeNote = {
  text: string | undefined;
  disabled: boolean;
  /** New text, "" to open the box, or null to close it and drop the note. */
  onChange: (text: string | null) => void;
  /** On an answered card the box sends on its own; an open card's notes go with its button. */
  onSend?: () => void;
};

type GiftBox = {
  url: string | null;
  busy: boolean;
  problem: string | null;
  canChange: boolean;
  onChange: (photo: File | null) => Promise<void>;
};

function GiftBoxAsk({ url, busy, problem, canChange, onChange }: GiftBox) {
  const input = useRef<HTMLInputElement>(null);
  const description = useId();
  return (
    <span
      className="plan-card-gift-box"
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
    >
      {url ? (
        <img className="plan-card-gift-box-thumb" src={url} alt="Your gift box" />
      ) : (
        <span className="plan-card-gift-box-icon">
          <svg
            width="18"
            height="18"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M3 8h18v4H3zm2 4v9h14v-9M12 8v13m0-13C5 8 5 2 8 3c2 0 4 3 4 5zm0 0c7 0 7-6 4-5-2 0-4 3-4 5z" />
          </svg>
        </span>
      )}
      <span className="plan-card-gift-box-words">
        <strong>{url ? "Your gift box is added" : "This idea shows a gift box"}</strong>
        <span id={description}>
          {url
            ? "This idea will show your box."
            : "Do you send it in your own box? Add a photo and the ad will show it. Without one, I’ll show a plain wrapped gift."}
        </span>
        {problem && (
          <span className="plan-card-gift-box-problem" role="alert">
            {problem}
          </span>
        )}
      </span>
      {canChange && (
        <span className="plan-card-gift-box-actions">
          <input
            ref={input}
            type="file"
            accept={PHOTO_TYPES.join(",")}
            hidden
            disabled={busy}
            onChange={(event) => {
              const photo = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              if (photo) void onChange(photo);
            }}
          />
          <button
            className={url ? "plan-card-gift-box-link" : "plan-card-gift-box-button"}
            type="button"
            disabled={busy}
            aria-describedby={description}
            onClick={() => input.current?.click()}
          >
            {!url && (
              <svg
                width="14"
                height="14"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M4 8h3l1.5-2.5h7L17 8h3v11H4z" />
                <circle cx="12" cy="13.2" r="3.2" />
              </svg>
            )}
            {busy ? "Adding…" : url ? "Change" : "Add a photo"}
          </button>
          {url && (
            <button
              className="plan-card-gift-box-link"
              type="button"
              disabled={busy}
              onClick={() => void onChange(null)}
            >
              Remove
            </button>
          )}
        </span>
      )}
    </span>
  );
}

function Question({
  question,
  chosen,
  pick,
  why,
  shown,
  readOnly,
  disabled,
  onChoose,
  typed,
  onType,
  onEnter,
}: {
  question: OtherQuestion;
  chosen: number | undefined;
  pick: number;
  why?: string;
  /** A length step's words and line for each choice in place of the saved ones, what one
   * choice adds to this ad, and the indexes of the choices shown, in the order shown. */
  shown?: Omit<ReturnType<typeof lengthStep>, "stand">;
  readOnly: boolean;
  disabled: boolean;
  onChoose: (index: number) => void;
  /** The owner's own answer under the choices on an Ideas card; undefined shows no box. */
  typed?: string;
  onType: (words: string) => void;
  onEnter: () => void;
}) {
  const name = useId();
  return (
    <>
      <p
        id={name}
        className="plan-card-question"
        data-passage-text={question.asks}
        data-passage-place={`${question.key}:asks`}
      >
        <PickedWords text={question.asks} place={`${question.key}:asks`} />
      </p>
      <div
        role={readOnly ? undefined : "radiogroup"}
        aria-labelledby={readOnly ? undefined : name}
        className="plan-card-rows"
      >
        {(shown?.order ?? question.choices.map((_, index) => index)).map((index) => {
          const choice = shown?.labels[index] ?? question.choices[index];
          const tradeoff =
            question.key === "length" ? (shown?.tradeoffs ?? question.tradeoffs)[index] : undefined;
          const picked = index === chosen;
          const recommendationId =
            question.key === "length" && index === pick ? `${name}-pick-${index}` : undefined;
          const tradeoffId = tradeoff ? `${name}-tradeoff-${index}` : undefined;
          const adds = shown?.adds?.index === index ? shown.adds.text : undefined;
          const addsId = adds ? `${name}-adds-${index}` : undefined;
          const reasonId = index === pick && why ? `${name}-reason-${index}` : undefined;
          const content = (
            <>
              <span className="plan-card-tick" data-shape="round" aria-hidden="true">
                {picked && <CheckIcon size={11} />}
              </span>
              <span className="plan-card-row-head">
                <span
                  className="plan-card-title"
                  data-passage-text={choice}
                  data-passage-place={`${question.key}:${index}`}
                >
                  <PickedWords
                    text={choice}
                    place={`${question.key}:${index}`}
                    inButton={!readOnly}
                  />
                </span>
                {index === pick && (
                  <span id={recommendationId} className="plan-card-pick">
                    Agent's pick
                  </span>
                )}
              </span>
              {tradeoff && (
                <span id={tradeoffId} className="plan-card-opens">
                  {tradeoff}
                </span>
              )}
              {adds && (
                <span id={addsId} className="plan-card-opens">
                  <span className="plan-card-adds-label">In this ad:</span> {adds}
                </span>
              )}
              {reasonId && (
                <span id={reasonId} className="plan-card-why">
                  {why}
                </span>
              )}
            </>
          );
          return readOnly ? (
            <div key={index} className="plan-card-row" data-picked={picked}>
              {content}
            </div>
          ) : (
            <button
              key={index}
              type="button"
              role="radio"
              className="plan-card-row"
              data-picked={picked}
              aria-label={choice}
              aria-describedby={
                [recommendationId, tradeoffId, addsId, reasonId].filter(Boolean).join(" ") ||
                undefined
              }
              aria-checked={picked}
              disabled={disabled}
              onClick={(event) => {
                if (!selectedWords(event)) onChoose(index);
              }}
            >
              {content}
            </button>
          );
        })}
      </div>
      {typed !== undefined &&
        (readOnly ? (
          typed && <p className="plan-card-idea plan-card-saved-idea">{typed}</p>
        ) : (
          <textarea
            className="plan-card-idea"
            aria-label="Or type your answer"
            placeholder="Or type your answer…"
            rows={1}
            value={typed}
            disabled={disabled}
            onKeyDown={(event) => {
              if (!enterActs(event)) return;
              event.preventDefault();
              onEnter();
            }}
            onChange={(event) => onType(event.target.value)}
          />
        ))}
    </>
  );
}

function isTyped(value: unknown): value is Record<string, string> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
