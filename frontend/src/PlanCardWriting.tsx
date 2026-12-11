import { useEffect, useState, type ReactNode } from "react";
import { clockText, useNow } from "./Working";

/** One idea of the Ideas card while the agent writes it: only the boxes the finished card
 * shows, each present once the agent has started it. Text may stop mid-word. */
export type WritingIdea = {
  title?: string;
  kind?: string;
  opens?: string;
  sells?: string;
  /** Added only once the idea is finished. */
  facts?: string[];
  shots?: { shows?: string }[];
};

/** The `card` part of the ideas wait answer (spec #1567): the Ideas card being written. */
export type WritingCard = {
  opening: string;
  /** One entry per idea the agent has started, in order. */
  ideas: WritingIdea[];
  /** The agent closed the ideas list and is writing its pick and questions. */
  ideas_done: boolean;
};

/** How many ideas the first Ideas card holds. */
const IDEAS = 3;
/** The page asks for the card's words about once a second: new words come in over a bit
 * less than that, so they run steadily without piling up. */
const FLOW_MS = 900;

type Piece = { key: string; text: string };

/** Every text of the card, in the order the agent writes them. */
function piecesOf(card: WritingCard): Piece[] {
  const pieces: Piece[] = [{ key: "opening", text: card.opening.replace(/\*\*/g, "") }];
  card.ideas.forEach((idea, index) => {
    const at = `idea${index}`;
    if (idea.title !== undefined) pieces.push({ key: `${at}:title`, text: idea.title });
    if (idea.opens !== undefined) pieces.push({ key: `${at}:opens`, text: idea.opens });
    idea.shots?.forEach((shot, number) =>
      pieces.push({ key: `${at}:shot${number}`, text: shot.shows ?? "" }),
    );
    if (idea.facts?.length) pieces.push({ key: `${at}:facts`, text: idea.facts.join(" · ") });
    if (idea.sells !== undefined) pieces.push({ key: `${at}:sells`, text: idea.sells });
  });
  return pieces;
}

/** A text's words, each with the spaces after it. */
function wordsOf(text: string): string[] {
  return text.match(/\s*\S+\s*/g) ?? [];
}

type Flow = {
  /** The texts the view was last given, by piece. */
  texts: Map<string, string>;
  /** The pieces in the order they arrived. */
  order: string[];
  /** How many of each piece's words are on screen. */
  shown: Map<string, number>;
  /** The piece the newest word went to: where the agent is writing. */
  last: string | null;
};

function reducedMotion() {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

/** The flow after a new answer. A piece that only grew keeps its words on screen; if any text
 * no longer continues what was shown (the agent rewrote the card), everything is shown as it
 * now is, with no words taken away one by one. */
function nextFlow(flow: Flow, pieces: Piece[], all: boolean): Flow {
  const texts = new Map(pieces.map(({ key, text }) => [key, text]));
  const continues = [...flow.texts].every(([key, text]) => texts.get(key)?.startsWith(text));
  const order = [
    ...flow.order.filter((key) => texts.has(key)),
    ...pieces.map(({ key }) => key).filter((key) => !flow.order.includes(key)),
  ];
  if (!continues || all) {
    const shown = new Map(pieces.map(({ key, text }) => [key, wordsOf(text).length]));
    const written = order.filter((key) => shown.get(key));
    return { texts, order, shown, last: written.at(-1) ?? null };
  }
  return { ...flow, texts, order };
}

/** How many words are still to come in. */
function backlog(flow: Flow) {
  return flow.order.reduce(
    (sum, key) => sum + wordsOf(flow.texts.get(key) ?? "").length - (flow.shown.get(key) ?? 0),
    0,
  );
}

/** Shows `count` more words, earliest piece first. */
function reveal(flow: Flow, count: number): Flow {
  const shown = new Map(flow.shown);
  let last = flow.last;
  let left = count;
  for (const key of flow.order) {
    if (left === 0) break;
    const total = wordsOf(flow.texts.get(key) ?? "").length;
    const now = shown.get(key) ?? 0;
    if (now >= total) continue;
    const more = Math.min(left, total - now);
    shown.set(key, now + more);
    left -= more;
    last = key;
  }
  return { ...flow, shown, last };
}

/** The card's words as they flow onto the screen: each answer's new words come in one after
 * another at a steady pace that empties the backlog in about the time between answers. */
function useFlow(card: WritingCard): Flow {
  const pieces = piecesOf(card);
  const key = JSON.stringify(pieces);
  const [state, setState] = useState(() => ({
    key,
    flow: nextFlow(
      { texts: new Map(), order: [], shown: new Map(), last: null },
      pieces,
      reducedMotion(),
    ),
  }));
  let flow = state.flow;
  if (state.key !== key) {
    flow = nextFlow(state.flow, pieces, reducedMotion());
    setState({ key, flow });
  }

  const waiting = backlog(flow);
  useEffect(() => {
    if (waiting === 0) return;
    const every = Math.min(300, Math.max(40, FLOW_MS / waiting));
    const step = Math.max(1, Math.round((waiting * every) / FLOW_MS));
    const timer = setInterval(
      () => setState((was) => ({ ...was, flow: reveal(was.flow, step) })),
      every,
    );
    return () => clearInterval(timer);
    // The pace is set once per answer, from the backlog it brought.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, waiting === 0]);
  return flow;
}

function Dot() {
  return <span className="plan-card-writing-dot" aria-hidden="true" />;
}

/** The Ideas card while the agent writes it: the finished card's frame and places, filling
 * in word by word, with nothing to tick, type or send. */
export function PlanCardWriting({ card, since }: { card: WritingCard; since: string | null }) {
  const flow = useFlow(card);
  const now = useNow();
  const started = since === null ? NaN : Date.parse(since);
  const ideas = card.ideas.slice(0, IDEAS);
  const finished = card.ideas_done ? ideas.length : Math.max(0, ideas.length - 1);
  const current = card.ideas_done || ideas.length === 0 ? -1 : ideas.length - 1;
  const count = card.ideas_done
    ? "Choosing my pick"
    : ideas.length === 0
      ? "Writing the ideas"
      : `Writing idea ${ideas.length} of ${IDEAS}`;
  // The agent writes at the newest word, or at the start of an idea with no words yet.
  const startedIdea =
    current >= 0 &&
    !flow.order.some((key) => key.startsWith(`idea${current}:`) && flow.shown.get(key));
  const writingAt = card.ideas_done ? null : startedIdea ? `idea${current}` : flow.last;

  /** The words of a piece that are on screen, or null while none is. */
  function words(key: string): ReactNode {
    const shown = flow.shown.get(key) ?? 0;
    if (shown === 0) return null;
    const all = wordsOf(flow.texts.get(key) ?? "").slice(0, shown);
    return (
      <>
        {all.map((word, index) => (
          <span key={index} className="plan-card-word">
            {word.trimStart()}
          </span>
        ))}
        {writingAt === key && <Dot />}
      </>
    );
  }

  const opening = words("opening");
  return (
    <div
      className="plan-card plan-card-writing"
      role="group"
      aria-label="Ideas card being written"
      aria-busy="true"
    >
      {opening && (
        <div className="prose">
          <p>{opening}</p>
        </div>
      )}
      <div className="plan-card-form">
        <div className="plan-card-head">
          <span className="working-ring" aria-hidden="true" />
          <span
            className="plan-card-count plan-card-writing-count"
            data-testid="writing-count"
            aria-live="polite"
            aria-atomic="true"
          >
            {count}
          </span>
          <div className="plan-card-progress" aria-hidden="true">
            {Array.from({ length: IDEAS }, (_, index) => (
              <span
                key={index}
                className="plan-card-writing-bar"
                data-state={index < finished ? "done" : index === current ? "now" : "waiting"}
              />
            ))}
          </div>
          {!Number.isNaN(started) && (
            <span className="plan-card-writing-clock" role="timer">
              {clockText((now - started) / 1000)}
            </span>
          )}
        </div>
        <p className="plan-card-question">Which ideas should I make?</p>
        <div className="plan-card-rows">
          {Array.from({ length: IDEAS }, (_, index) => {
            const idea = ideas[index];
            if (idea === undefined) {
              return (
                <div key={index} className="plan-card-ghost" aria-hidden="true">
                  <i />
                  <i />
                  <i />
                </div>
              );
            }
            const at = `idea${index}`;
            const title = words(`${at}:title`);
            const opens = words(`${at}:opens`);
            const facts = words(`${at}:facts`);
            const sells = words(`${at}:sells`);
            const shots = (idea.shots ?? [])
              .map((_, number) => words(`${at}:shot${number}`))
              .filter((shot) => shot !== null);
            return (
              <div key={index} className="plan-card-row" data-writing="true">
                <span className="plan-card-tick" data-shape="square" aria-hidden="true" />
                {writingAt === at ? (
                  <span className="plan-card-row-head">
                    <Dot />
                  </span>
                ) : (
                  title && (
                    <span className="plan-card-row-head">
                      <span className="plan-card-title">{title}</span>
                    </span>
                  )
                )}
                {opens && <span className="plan-card-opens">{opens}</span>}
                {shots.length > 0 && (
                  <span className="plan-card-shots" role="list" aria-label="Shots">
                    {shots.map((shot, number) => (
                      <span key={number} className="plan-card-shot" role="listitem">
                        <span className="plan-card-shot-number">{number + 1}.</span>
                        <span>{shot}</span>
                      </span>
                    ))}
                  </span>
                )}
                {facts && <span className="plan-card-facts">{facts}</span>}
                {sells && (
                  <span className="plan-card-sells">
                    <span className="plan-card-sells-label">Sells:</span> {sells}
                  </span>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
