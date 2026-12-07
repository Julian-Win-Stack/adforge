import type { Attachment, Message, SceneTime } from "./api";

/** Where a finished ad's message is, the chat shows this small card instead of a player: a
 * small picture of the ad, its name ("Ad 1", or "Your ad" in a chat with one ad) and the
 * idea's title, its length when known, and "Watch". A press opens the ads panel on the ad.
 * An older video of an ad says "Earlier version" and opens that ad's earlier versions. */
export function AdReady({
  attachment,
  label,
  title,
  picture,
  earlier,
  onOpen,
}: {
  attachment: Attachment;
  label: string;
  title: string | null;
  picture: string | null;
  earlier: boolean;
  onOpen: () => void;
}) {
  const length = adLength(attachment.scene_times);
  const said = earlier ? "Earlier version" : "Watch";
  return (
    <button type="button" className="finished-card" onClick={onOpen}>
      {picture ? (
        <img className="finished-card-picture" src={picture} alt="" loading="lazy" />
      ) : (
        <video
          className="finished-card-picture"
          src={`${attachment.url}#t=0.1`}
          muted
          playsInline
          preload="metadata"
          tabIndex={-1}
          aria-hidden="true"
        />
      )}
      <span className="finished-card-text">
        <strong>
          {label}
          {title && ` · ${title}`}
        </strong>
        <span>{length === null ? said : `${clock(length)} · ${said}`}</span>
      </span>
    </button>
  );
}

/** How long a finished ad plays, from where its last scene ends; null when its scenes' times
 * weren't kept. */
export function adLength(times: SceneTime[] | null | undefined): number | null {
  if (!times || times.length === 0) return null;
  return Math.max(...times.map((time) => time.end));
}

/** Each ad's idea title, by ad number, as the answered Ideas card gives it. A card answered
 * with one idea names no ad: its title is under 0, for a chat with one ad. An idea the owner
 * typed has no title. */
export function ideaTitles(messages: Message[]): Map<number, string> {
  const titles = new Map<number, string>();
  const answers = new Map(
    messages.flatMap((message) =>
      message.answers_plan_card && message.plan_card_answer
        ? [[message.answers_plan_card, message.plan_card_answer] as const]
        : [],
    ),
  );
  for (const message of messages) {
    const card = message.plan_card;
    if (!card) continue;
    const answer = answers.get(card.id) ?? card.answer;
    const plans = card.questions.find((question) => question.key === "plan");
    if (!answer || !plans) continue;
    const titleOf = (index: unknown) => {
      const choice = typeof index === "number" ? plans.choices[index] : undefined;
      return typeof choice === "object" && choice.title ? choice.title : null;
    };
    const picked = Array.isArray(answer.plan) ? answer.plan : [answer.plan];
    const ads = (answer as { ads?: unknown }).ads;
    if (Array.isArray(ads)) {
      ads.forEach((ad, index) => {
        const title = titleOf(picked[index]);
        if (typeof ad === "number" && title) titles.set(ad, title);
      });
    } else {
      const title = titleOf(picked[0]);
      if (title) titles.set(0, title);
    }
    // Ads the agent started from the card after the answer, or from a changed idea, are
    // named by the card itself.
    const named = (answer as { ad_titles?: Record<string, string> }).ad_titles;
    for (const [ad, title] of Object.entries(named ?? {})) titles.set(Number(ad), title);
  }
  return titles;
}

/** Seconds as the player says them: 0:08. */
export function clock(seconds: number) {
  const whole = Math.floor(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}
