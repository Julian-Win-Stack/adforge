import { useState, type ReactNode } from "react";
import {
  setCardGiftBox,
  type Attachment,
  type CardState,
  type Message,
  type PlanCard,
  type PlanCardAnswer,
  type PlanCardChanges,
  type PlanCardDraft,
  type FreeAdsLimit,
} from "./api";
import { PlanCardView, withAsks, type IdeaAsks, type IdeasLeft } from "./PlanCard";
import { wordCount } from "./PagePanel";
import { useWaitingLook, WaitingMessage } from "./WaitingMessage";
import { exactTimeInZone } from "./activityParts";
import { AgentProse } from "./AgentProse";
import { MarkedFixes } from "./MarkedFixes";
import { OtherProductCard } from "./OtherProductCard";
import { ownerLinks } from "./ownerLinks";
import { PassageMessage, SentReplies } from "./Passages";

/** One owner or agent message's row: what was said (who said it is its name, not a label), what it carries, an Ideas card
 * it asks with, and, for the owner's, whether the agent has read it yet. */
export function ChatMessage({
  message,
  sessionId,
  attachmentView,
  cardStates,
  cardAnswers,
  answerCard,
  changeCard,
  keepCardDraft,
  producerReadUpTo,
  cardOnHold = false,
  pendingPastedPages,
  taken,
  onEdited,
  onRefresh,
  freeAds = null,
  handedOver = false,
  onHandedOver,
  showTime = false,
  ideasLeft = null,
  ideaAsks,
}: {
  message: Message;
  sessionId: string | null;
  attachmentView: (message: Message, attachment: Attachment, index: number) => ReactNode;
  cardStates: Map<number, CardState>;
  cardAnswers: Map<number, PlanCard["answer"]>;
  answerCard: (card: number, answer: PlanCardAnswer) => Promise<void>;
  changeCard: (card: number, changes: PlanCardChanges) => Promise<void>;
  /** Keeps what the owner has done on an open Ideas card, to save before a chat message. */
  keepCardDraft?: (card: number, draft: PlanCardDraft) => void;
  producerReadUpTo: number | null;
  /** Whether this message's open Ideas card waits while the agent works on a later message. */
  cardOnHold?: boolean;
  pendingPastedPages: readonly number[];
  taken: readonly number[];
  onEdited: (edited: Message | null) => void;
  onRefresh: () => void;
  /** What the chat's owner may still start in it under the free ad limit, or null. */
  freeAds?: FreeAdsLimit | null;
  /** The ideas of the chat's newest answered Ideas card that have no ad yet, on its message,
   * and what their buttons do. */
  ideasLeft?: IdeasLeft | null;
  ideaAsks?: IdeaAsks;
  /** This message's Ideas card takes the place of the card the agent was writing: its words
   * stay put and only its controls fade in. */
  handedOver?: boolean;
  /** Told once the controls have faded in, so they don't fade again when shown later. */
  onHandedOver?: () => void;
  /** Staff see exactly when it was sent, under it. */
  showTime?: boolean;
}) {
  const fixes = message.role === "user" ? message.fixes : null;
  const fixPhotos = new Set(fixes?.fixes.flatMap((fix) => fix.photos));
  const outsideFix = (attachment: Attachment) =>
    attachment.kind !== "picture" || !fixPhotos.has(attachment.position);
  const waiting =
    message.role === "user" &&
    sessionId !== null &&
    (message.pasted_page
      ? pendingPastedPages.includes(message.seq)
      : producerReadUpTo !== null && message.seq > producerReadUpTo);
  const waitingLook = useWaitingLook(waiting);
  return (
    <li
      className={`message ${message.role}${waitingLook.className}${handedOver ? " message-handed-over" : ""}`}
      aria-label={message.role === "user" ? "Your message" : "The agent's message"}
      onClick={waitingLook.onClick}
      onAnimationEnd={(event) => {
        if (handedOver && event.animationName === "plan-card-controls-in") onHandedOver?.();
      }}
      data-passage-message={message.role === "agent" ? message.seq : undefined}
    >
      {message.pasted_page ? (
        <PastedPage message={message} />
      ) : (
        <>
          {fixes ? (
            <MarkedFixes marked={fixes} attachments={message.attachments} />
          ) : message.passages?.length ? (
            <div className="bubble passage-message">
              <SentReplies passages={message.passages} />
              {message.text_after_passages && <p>{message.text_after_passages}</p>}
            </div>
          ) : (
            message.text &&
            (message.role === "user" ? (
              <OwnerWords text={message.text} />
            ) : (
              <AgentProse text={message.text} message={message.seq} />
            ))
          )}
          {message.attachments.some(outsideFix) && (
            <div className="attachments">
              {message.attachments.map(
                (attachment, index) =>
                  outsideFix(attachment) && attachmentView(message, attachment, index),
              )}
            </div>
          )}
          {message.other_product && <OtherProductCard product={message.other_product} found />}
          {message.plan_card && (
            <PassageMessage message={message.seq}>
              <PlanCardView
                card={message.plan_card}
                revision={message.change}
                state={cardStates.get(message.plan_card.id) ?? "open"}
                onHold={cardOnHold}
                answer={cardAnswers.get(message.plan_card.id) ?? message.plan_card.answer}
                onAnswer={(answer) => answerCard(message.plan_card!.id, answer)}
                onChangeIdeas={(changes) => changeCard(message.plan_card!.id, changes)}
                onDraft={(draft) => keepCardDraft?.(message.plan_card!.id, draft)}
                limit={freeAds}
                more={ideasLeft && ideaAsks ? withAsks(ideasLeft, ideaAsks) : null}
                onGiftBox={
                  sessionId === null
                    ? undefined
                    : (photo) => setCardGiftBox(sessionId, message.plan_card!.id, photo)
                }
              />
            </PassageMessage>
          )}
        </>
      )}
      {message.role === "user" && sessionId !== null && (
        <WaitingMessage
          sessionId={sessionId}
          seq={message.seq}
          text={message.text}
          editable={!fixes && !message.passages?.length}
          waiting={waiting}
          taken={taken.includes(message.seq) || Boolean(message.answers_plan_card)}
          sendable={!message.pasted_page}
          sendingNow={Boolean(message.sending_now)}
          onChange={onEdited}
          onRefresh={onRefresh}
        />
      )}
      {showTime && (
        <p className="message-time">
          <time dateTime={message.created_at}>{exactTimeInZone(message.created_at)}</time>
          {message.written_by && ` · written by ${message.written_by}`}
        </p>
      )}
    </li>
  );
}

/** The owner's words in a filled bubble, with each web link taken out of them and shown under
 * them as a small chip; a message of only links is only its chips. */
function OwnerWords({ text }: { text: string }) {
  const { words, links } = ownerLinks(text);
  const chips = links.length > 0 && (
    <div className="link-chips">
      {links.map((link, index) => (
        <a
          key={index}
          className="link-chip"
          href={link.href}
          title={link.href}
          target="_blank"
          rel="noreferrer"
        >
          {link.label}
        </a>
      ))}
    </div>
  );
  if (!words) return chips;
  return (
    <div className="bubble">
      <p>{words}</p>
      {chips}
    </div>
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
