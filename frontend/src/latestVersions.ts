import type { Attachment, Message } from "./api";
import { attachmentAd, isFinishedAd } from "./scenes";

/** One row of the Latest versions box: an ad's newest finished video, and whether it is New
 * (it came after the owner last wrote before the box). */
export interface LatestRow {
  ad: number;
  message: Message;
  attachment: Attachment;
  fresh: boolean;
}

/** The chat's one Latest versions box: the newest finished video of every ad not dropped, in
 * ad order, and where it goes. `before` is the first owner message after the newest finished
 * video of any ad (a dropped ad's too), which the box sits right above; null puts it last in the conversation. `newest` is
 * that video's message, so the box keeps one identity until a newer video moves it. */
export interface LatestVersions {
  rows: LatestRow[];
  before: number | null;
  newest: number;
}

/** Works the box out from the messages in chat order; null while no ad that is left has a
 * finished video. */
export function latestVersions(
  messages: readonly Message[],
  dropped: readonly number[],
): LatestVersions | null {
  const latest = new Map<number, { message: Message; attachment: Attachment; at: number }>();
  messages.forEach((message, at) => {
    for (const attachment of message.attachments) {
      if (isFinishedAd(message, attachment))
        latest.set(attachmentAd(message, attachment), { message, attachment, at });
    }
  });
  const kept = [...latest.entries()].filter(([ad]) => !dropped.includes(ad));
  if (kept.length === 0) return null;
  // Where the box goes counts every ad's newest video, a dropped ad's too: dropping an ad
  // doesn't move the box, only a new video does.
  const newestAt = Math.max(...[...latest.values()].map(({ at }) => at));
  const ownerAfter = messages.slice(newestAt + 1).find((message) => message.role === "user");
  let lastOwnerBefore = -1;
  messages.slice(0, newestAt).forEach((message, at) => {
    if (message.role === "user") lastOwnerBefore = at;
  });
  return {
    rows: kept
      .sort(([a], [b]) => a - b)
      .map(([ad, { message, attachment, at }]) => ({
        ad,
        message,
        attachment,
        fresh: at > lastOwnerBefore,
      })),
    before: ownerAfter?.seq ?? null,
    newest: messages[newestAt].seq,
  };
}

/** Whether a message only carried videos the box now shows, so it has nothing left to draw. */
export function onlyInBox(message: Message, box: LatestVersions | null): boolean {
  if (!box || message.role !== "agent" || message.text || message.plan_card) return false;
  if (message.passages?.length || message.tries || message.watch) return false;
  if (message.attachments.length === 0) return false;
  const inBox = new Set(box.rows.map((row) => row.attachment));
  return message.attachments.every((attachment) => inBox.has(attachment));
}
