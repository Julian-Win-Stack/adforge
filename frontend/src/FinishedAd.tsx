import { useId, useRef } from "react";
import type { Attachment, Message } from "./api";
import { useSaveMenus } from "./downloadLock";
import type { LatestVersions } from "./latestVersions";
import { usePreloadWhenNear } from "./nearScreen";
import { useAskAgain } from "./previewCopy";
import { useSavedVideo } from "./useSavedVideo";

/** Where a finished ad's message is, the chat shows this small card instead of a player: a
 * small picture of the ad, its name ("Ad 1", or "Your ad" in a chat with one ad) and the
 * idea's title, its length when known, and "Watch". A press opens the ads panel on the ad.
 * An older video of an ad says "Earlier version" and opens that ad's earlier versions. In the
 * Latest versions box a video that just changed carries a small New mark (`fresh`). */
export function AdReady({
  attachment,
  label,
  title,
  picture,
  earlier,
  fresh = false,
  onOpen,
}: {
  attachment: Attachment;
  label: string;
  title: string | null;
  picture: string | null;
  earlier: boolean;
  fresh?: boolean;
  onOpen: () => void;
}) {
  const firstFrame = useRef<HTMLVideoElement>(null);
  const preload = usePreloadWhenNear(firstFrame);
  const src = useSavedVideo(firstFrame, picture ? "" : `${attachment.url}#t=0.1`, {
    save: false,
  });
  useAskAgain(firstFrame, src ?? "");
  const saveMenus = useSaveMenus();
  const length = attachment.seconds ?? null;
  const said = earlier ? "Earlier version" : "Watch";
  return (
    <button
      type="button"
      className="finished-card"
      data-thing={label}
      data-seen="Finished ad card"
      data-seen-key={attachment.url}
      onClick={onOpen}
    >
      {picture ? (
        <img className="finished-card-picture" src={picture} alt="" loading="lazy" />
      ) : (
        <video
          ref={firstFrame}
          className="finished-card-picture"
          src={src}
          muted
          playsInline
          preload={preload}
          tabIndex={-1}
          aria-hidden="true"
          {...saveMenus}
        />
      )}
      <span className="finished-card-text">
        <strong>
          {label}
          {title && ` · ${title}`}
        </strong>
        <span>{length === null ? said : `${clock(length)} · ${said}`}</span>
      </span>
      {fresh && <span className="latest-versions-new">New</span>}
    </button>
  );
}

/** The chat's one Latest versions box: each ad's newest finished video as a row, in ad order,
 * the ones that just changed marked New. Where it goes in the conversation is the chat's. */
export function LatestVersionsBox({
  box,
  row,
}: {
  box: LatestVersions;
  row: (
    latest: LatestVersions["rows"][number],
  ) => Omit<Parameters<typeof AdReady>[0], "attachment" | "earlier" | "fresh">;
}) {
  const heading = useId();
  return (
    <section className="latest-versions" aria-labelledby={heading}>
      <h2 id={heading} className="latest-versions-heading">
        {box.rows.length === 1 ? "Latest version" : "Latest versions"}
      </h2>
      <ul role="list" className="latest-versions-rows">
        {box.rows.map((latest) => (
          <li key={latest.ad}>
            <AdReady
              attachment={latest.attachment}
              earlier={false}
              fresh={latest.fresh}
              {...row(latest)}
            />
          </li>
        ))}
      </ul>
    </section>
  );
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
