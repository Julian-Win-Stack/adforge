import { useEffect, useState } from "react";
import { ACTIVITY_REFRESH_MS, seenAgo, StepsStrip, When } from "./activityParts";
import {
  feedbackPerson,
  listFeedback,
  type Feedback,
  type FeedbackPerson,
  type FeedbackRow,
} from "./activityApi";
import { ApiError } from "./api";
import { ChatLink } from "./ChatLink";
import { OpenThread } from "./ShopThread";

const saidWrong = (e: unknown, otherwise: string) =>
  e instanceof ApiError ? e.message : otherwise;

/** Staff's Feedback: what each shop answered under the video it was sent, newest first. A press
 * on one opens all there is about the person. */
export function FeedbackTab({
  onOpenChat,
  onOpenPerson,
}: {
  onOpenChat: (sessionId: string) => void;
  /** Opens a shop's whole timeline on the People tab. */
  onOpenPerson: (id: number) => void;
}) {
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<number | null>(null);

  useEffect(() => {
    let stale = false;
    const load = () =>
      listFeedback()
        .then((found) => {
          if (stale) return;
          setFeedback(found);
          setError(null);
        })
        .catch((e: unknown) => {
          if (!stale) setError(saidWrong(e, "Couldn't load the feedback."));
        });
    void load();
    const timer = window.setInterval(() => void load(), ACTIVITY_REFRESH_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, []);

  return (
    <>
      {error && (
        <p role="alert" className="activity-error">
          {error}
        </p>
      )}
      <div className="activity-body" data-picked={picked !== null || undefined}>
        <div className="activity-people">
          {feedback === null ? (
            !error && (
              <p className="invite-dialog-text" role="status">
                Getting the feedback...
              </p>
            )
          ) : (
            <>
              <p className="feedback-count">
                <strong>{feedback.watched_to_the_end}</strong> watched to the end,{" "}
                <strong>{feedback.saw_the_question}</strong> saw the question,{" "}
                <strong>{feedback.answered}</strong> answered
              </p>
              <p className="activity-quiet">
                People, since the question went under the videos on{" "}
                <When at={feedback.asked_from} words={day(feedback.asked_from)} />. Seeing it is
                recorded from <When at={feedback.saw_from} words={day(feedback.saw_from)} />. Your
                own looks are left out.
              </p>
              {feedback.answers.length === 0 ? (
                <p className="invite-dialog-text">No one has answered yet.</p>
              ) : (
                <ul className="activity-people-list" aria-label="Answers">
                  {feedback.answers.map((one) => (
                    <AnswerRow
                      key={one.id}
                      row={one}
                      picked={one.id === picked}
                      onPick={setPicked}
                      onOpenChat={onOpenChat}
                    />
                  ))}
                </ul>
              )}
            </>
          )}
        </div>
        {picked !== null && (
          <Person
            key={picked}
            id={picked}
            onBack={() => setPicked(null)}
            onPick={setPicked}
            onOpenChat={onOpenChat}
            onOpenPerson={onOpenPerson}
          />
        )}
      </div>
    </>
  );
}

function day(at: string): string {
  return new Date(at).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

/** An answer: the shop and what it said open the person; its thread and chat are links. */
function AnswerRow({
  row,
  picked = false,
  onPick,
  onOpenChat,
}: {
  row: FeedbackRow;
  picked?: boolean;
  onPick: (id: number) => void;
  onOpenChat: (sessionId: string) => void;
}) {
  return (
    <li className="activity-person-item">
      <button
        type="button"
        className="activity-person"
        aria-label={`${row.shop}: ${row.answer}`}
        aria-current={picked || undefined}
        onClick={() => onPick(row.id)}
      >
        <span className="activity-shop-name">{row.shop}</span>
        <span className="feedback-answer">{row.answer}</span>
        {row.text && <span className="feedback-text">“{row.text}”</span>}
        <span className="activity-person-facts">
          <When at={row.at} words={seenAgo(row.at)} />
          <span>
            {row.video}, {row.watched}
          </span>
          {row.downloaded && <span>downloaded it</span>}
        </span>
      </button>
      <WaysIn row={row} onOpenChat={onOpenChat} />
    </li>
  );
}

function WaysIn({
  row,
  onOpenChat,
}: {
  row: FeedbackRow;
  onOpenChat: (sessionId: string) => void;
}) {
  return (
    <p className="feedback-ways">
      {row.thread_url ? (
        <OpenThread shop={row.shop} url={row.thread_url} />
      ) : (
        <span>{row.no_thread}</span>
      )}
      {row.session.hidden ? (
        <span>Its chat was deleted</span>
      ) : (
        <ChatLink
          id={row.session.id}
          className="activity-thread tap-area"
          label={`Open chat of ${row.shop}`}
          onOpen={onOpenChat}
        >
          Open chat
        </ChatLink>
      )}
    </p>
  );
}

/** All there is about one person: their answer, the video, what they did with it, what else
 * they said, and their steps in the app. */
function Person({
  id,
  onBack,
  onPick,
  onOpenChat,
  onOpenPerson,
}: {
  id: number;
  onBack: () => void;
  onPick: (id: number) => void;
  onOpenChat: (sessionId: string) => void;
  onOpenPerson: (id: number) => void;
}) {
  const [found, setFound] = useState<FeedbackPerson | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let stale = false;
    const load = () =>
      feedbackPerson(id)
        .then((one) => {
          if (stale) return;
          setFound(one);
          setError(null);
        })
        .catch((e: unknown) => {
          if (!stale) setError(saidWrong(e, "Couldn't load this person."));
        });
    void load();
    const timer = window.setInterval(() => void load(), ACTIVITY_REFRESH_MS);
    return () => {
      stale = true;
      window.clearInterval(timer);
    };
  }, [id]);

  return (
    <section className="activity-timeline" aria-label={found?.shop ?? "This person"}>
      <button type="button" className="text-button activity-back tap-area" onClick={onBack}>
        Back to feedback
      </button>
      {error && (
        <p role="alert" className="activity-error">
          {error}
        </p>
      )}
      {found === null ? (
        !error && (
          <p className="invite-dialog-text" role="status">
            Getting everything about them...
          </p>
        )
      ) : (
        <Everything found={found} {...{ onPick, onOpenChat, onOpenPerson }} />
      )}
    </section>
  );
}

function Everything({
  found,
  onPick,
  onOpenChat,
  onOpenPerson,
}: {
  found: FeedbackPerson;
  onPick: (id: number) => void;
  onOpenChat: (sessionId: string) => void;
  onOpenPerson: (id: number) => void;
}) {
  const { person } = found;
  return (
    <div className="activity-rows feedback-person">
      <h3 className="activity-shop-name">{found.shop}</h3>
      {found.wrote_to && (
        <p className="activity-person-facts">
          <span>You wrote to {found.wrote_to}</span>
        </p>
      )}
      <WaysIn row={found} onOpenChat={onOpenChat} />
      <p className="feedback-answer">{found.answer}</p>
      {found.text && <p className="feedback-text">“{found.text}”</p>}
      <p className="activity-person-facts">
        <When at={found.at} />
      </p>

      <h4>The video</h4>
      {found.video_file ? (
        <video
          className="feedback-video"
          src={found.video_file}
          aria-label={found.video}
          controls
          playsInline
          preload="metadata"
        />
      ) : (
        <p className="activity-quiet">The video file is no longer kept.</p>
      )}
      <p className="activity-row-links">
        <span>{found.video}</span>
        {found.video_stopped || found.session.hidden ? (
          <span>Its link no longer works</span>
        ) : (
          <a className="tap-area" href={found.video_link} target="_blank" rel="noreferrer">
            Open the page they saw ↗
          </a>
        )}
      </p>

      <h4>What they did with your videos</h4>
      {found.seen.length === 0 ? (
        <p className="activity-quiet">Nothing was recorded besides the answer.</p>
      ) : (
        <ul className="feedback-list" aria-label="What they did">
          {found.seen.map((one) => (
            <li key={one.id}>
              <When at={one.at} />
              <span>
                {[`${one.video}: ${one.what}`, one.device, one.browser].filter(Boolean).join(" · ")}
              </span>
            </li>
          ))}
        </ul>
      )}
      {found.seen_in_all > found.seen.length && (
        <p className="activity-quiet">
          Showing the newest {found.seen.length} of {found.seen_in_all}.
        </p>
      )}
      {found.other_people > 0 && (
        <p className="activity-quiet">
          {found.other_people === 1
            ? "1 other person or device opened this video too."
            : `${found.other_people} other people or devices opened this video too.`}
        </p>
      )}

      {found.other_answers.length > 0 && (
        <>
          <h4>Their other answers</h4>
          <ul className="activity-people-list" aria-label="Their other answers">
            {found.other_answers.map((one) => (
              <AnswerRow key={one.id} row={one} onPick={onPick} onOpenChat={onOpenChat} />
            ))}
          </ul>
        </>
      )}

      <h4>In the app</h4>
      {person === null ? (
        <p className="activity-quiet">{found.no_person}</p>
      ) : (
        <>
          <p className="activity-person-facts">
            {person.id === null ? (
              <span>Not started yet</span>
            ) : (
              <>
                <span>{person.email}</span>
                <span>{count(person.chats, "chat")}</span>
                <span>{count(person.ads_finished, "finished ad")}</span>
                {person.last_seen_at && <span>last seen {seenAgo(person.last_seen_at)}</span>}
              </>
            )}
          </p>
          <StepsStrip person={person} />
          {person.id !== null && (
            <button
              type="button"
              className="text-button feedback-timeline tap-area"
              onClick={() => onOpenPerson(person.id!)}
            >
              See everything they did in the app
            </button>
          )}
        </>
      )}
    </div>
  );
}

function count(many: number, what: string): string {
  return `${many} ${what}${many === 1 ? "" : "s"}`;
}
