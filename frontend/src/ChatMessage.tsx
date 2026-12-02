import { useState, type ReactNode } from "react";
import type { Attachment, Message, PlanCard, PlanCardAnswer } from "./api";
import { PlanCardView } from "./PlanCard";
import { wordCount } from "./PagePanel";
import { useWaitingLook, WaitingMessage } from "./WaitingMessage";
import { AgentProse } from "./AgentProse";
import { SparkIcon } from "./icons";

/** One owner or agent message's row: who said it, what was said, what it carries, an Ideas card
 * it asks with, and, for the owner's, whether the agent has read it yet. */
export function ChatMessage({
  message,
  sessionId,
  attachmentView,
  cardStates,
  cardAnswers,
  answerCard,
  producerReadUpTo,
  pendingPastedPages,
  taken,
  onEdited,
  onRefresh,
}: {
  message: Message;
  sessionId: string | null;
  attachmentView: (message: Message, attachment: Attachment, index: number) => ReactNode;
  cardStates: Map<number, PlanCard["state"]>;
  cardAnswers: Map<number, PlanCard["answer"]>;
  answerCard: (card: number, answer: PlanCardAnswer) => Promise<void>;
  producerReadUpTo: number | null;
  pendingPastedPages: readonly number[];
  taken: readonly number[];
  onEdited: (edited: Message | null) => void;
  onRefresh: () => void;
}) {
  const waiting =
    message.role === "user" &&
    sessionId !== null &&
    (message.pasted_page
      ? pendingPastedPages.includes(message.seq)
      : producerReadUpTo !== null && message.seq > producerReadUpTo);
  const waitingLook = useWaitingLook(waiting);
  return (
    <li
      className={`message ${message.role}${waitingLook.className}`}
      onClick={waitingLook.onClick}
      data-passage-message={message.role === "agent" ? message.seq : undefined}
    >
      <strong className="who">
        {message.role === "agent" && (
          <span className="who-mark">
            <SparkIcon size={11} />
          </span>
        )}
        {message.role === "user" ? "You" : "Agent"}
      </strong>
      {message.pasted_page ? (
        <PastedPage message={message} />
      ) : (
        <>
          {message.passages?.length ? (
            <div className="bubble passage-message">
              {message.passages.map((passage, index) => (
                <div key={index}>
                  <blockquote className="passage-quote">{passage.text}</blockquote>
                  <p>{passage.comment}</p>
                </div>
              ))}
              {message.text_after_passages && <p>{message.text_after_passages}</p>}
            </div>
          ) : (
            message.text &&
            (message.role === "user" ? (
              <p className="bubble">{message.text}</p>
            ) : (
              <AgentProse text={message.text} />
            ))
          )}
          {message.attachments.length > 0 && (
            <div className="attachments">
              {message.attachments.map((attachment, index) =>
                attachmentView(message, attachment, index),
              )}
            </div>
          )}
          {message.plan_card && (
            <PlanCardView
              card={message.plan_card}
              state={cardStates.get(message.plan_card.id) ?? "open"}
              answer={cardAnswers.get(message.plan_card.id) ?? message.plan_card.answer}
              onAnswer={(answer) => answerCard(message.plan_card!.id, answer)}
            />
          )}
        </>
      )}
      {message.role === "user" && sessionId !== null && (
        <WaitingMessage
          sessionId={sessionId}
          seq={message.seq}
          text={message.text}
          editable={!message.passages?.length}
          waiting={waiting}
          taken={taken.includes(message.seq) || Boolean(message.answers_plan_card)}
          onChange={onEdited}
          onRefresh={onRefresh}
        />
      )}
    </li>
  );
}

/** A page the owner pasted in the page panel: a short card of what was sent, since a whole
 * page as a chat bubble would fill the chat. Its text is one tap away. */
function PastedPage({ message }: { message: Message }) {
  const [open, setOpen] = useState(false);
  const pictures = message.attachments.filter((attachment) => attachment.kind === "picture");
  return (
    <div className="pasted-page" role="group" aria-label="Your product page">
      <div className="pasted-page-top">
        <strong>Your product page</strong>
        <span>
          {wordCount(message.text)} · {pictures.length} photo{pictures.length === 1 ? "" : "s"}
        </span>
      </div>
      {pictures.length > 0 && (
        <div className="pasted-page-photos">
          {pictures.map((attachment) => (
            <a key={attachment.position} href={attachment.url} target="_blank" rel="noreferrer">
              <img
                src={attachment.url}
                alt={`Photo you attached (${attachment.position})`}
                loading="lazy"
              />
            </a>
          ))}
        </div>
      )}
      {open && <p className="pasted-page-text">{message.text}</p>}
      <button type="button" className="pasted-page-toggle" onClick={() => setOpen((was) => !was)}>
        {open ? "Hide the text" : "Show the text"}
      </button>
    </div>
  );
}
