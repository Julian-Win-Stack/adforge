import { useRef, useState, type ReactNode } from "react";
import type { Attachment, FreeAdsLimit, Message, MessageTries, OwnerCheck, TryClip } from "./api";
import { useSaveMenus } from "./downloadLock";
import { LimitStop, stopped } from "./FreeAdsStop";
import { clipFixName, clipFixTitle, MarkClipFix, type OpenMarkFix } from "./MarkClipFix";
import { attachmentAd, messageAd } from "./scenes";
import { FullscreenFrame } from "./FullscreenFrame";
import { OtherProductCard } from "./OtherProductCard";
import { usePreloadWhenNear } from "./nearScreen";

/** A notice's own row: its text, which may open the clip it is about, and what it carries. A
 * notice saying the free ad limit stopped an ad shows the stop box while none can start. */
export function NoticeRow({
  message,
  attachmentView,
  onWatch,
  freeAds = null,
}: {
  message: Message;
  attachmentView: (message: Message, attachment: Attachment, index: number) => ReactNode;
  onWatch: (message: Message, target: NonNullable<Message["watch"]>) => void;
  /** What the chat's owner may still start in it under the free ad limit, or null. */
  freeAds?: FreeAdsLimit | null;
}) {
  const target = message.watch;
  return (
    <>
      <NoticeText
        text={message.text}
        ownerCheck={target?.owner_check}
        onWatch={target ? () => onWatch(message, target) : undefined}
        tone={message.level === "problem" ? "needs-you" : "info"}
      />
      {message.attachments.length > 0 && (
        <div className="attachments">
          {message.attachments.map((attachment, index) =>
            attachmentView(message, attachment, index),
          )}
        </div>
      )}
      {message.wants_more_ads && stopped(freeAds) && <LimitStop limit={freeAds} />}
      {message.other_product && <OtherProductCard product={message.other_product} />}
    </>
  );
}

/** Every try of a scene's clip the clip judge failed every try of, side by side, each with
 * what the judge still sees wrong in it, the app's pick marked and why it stopped trying. One
 * is put in the ad on the scene's card, the one place to pick, as the notice says. */
export function TriesView({
  text,
  tries,
  adLabel,
  onMarkFix,
}: {
  text: string;
  tries: MessageTries;
  adLabel?: string;
  onMarkFix: OpenMarkFix;
}) {
  return (
    <div className="tries" role="group" aria-label={`Every try at scene ${tries.scene}'s clip`}>
      <p className="tries-title">{text}</p>
      {tries.reason && <p className="tries-reason">Why it stopped trying: {tries.reason}</p>}
      <ol className="tries-clips">
        {tries.clips.map((each) => (
          <TryView
            key={each.clip}
            attempt={each}
            scene={tries.scene}
            picked={each.clip === tries.picked}
            adLabel={adLabel}
            onMarkFix={onMarkFix}
          />
        ))}
      </ol>
    </div>
  );
}

function TryView({
  attempt,
  scene,
  picked,
  adLabel,
  onMarkFix,
}: {
  attempt: TryClip;
  scene: number;
  picked: boolean;
  adLabel?: string;
  onMarkFix: OpenMarkFix;
}) {
  const player = useRef<HTMLVideoElement>(null);
  const preload = usePreloadWhenNear(player);
  const saveMenus = useSaveMenus();
  const title = clipFixTitle(clipFixName(scene, adLabel), attempt.version);
  return (
    <li className="try" aria-label={attempt.name} data-thing={`Scene ${scene}, ${attempt.name}`}>
      <FullscreenFrame video={player} name={`Watch Scene ${scene}, ${attempt.name} full screen`}>
        <video
          ref={player}
          className="video"
          controls
          {...saveMenus}
          playsInline
          preload={preload}
          src={attempt.url}
          aria-label={`Scene ${scene}, ${attempt.name}`}
        />
      </FullscreenFrame>
      <MarkClipFix
        player={player}
        action={{
          name: attempt.name,
          open: onMarkFix,
          source: {
            label: `${title} · ${attempt.name}`,
            url: attempt.url,
            video: { clip: attempt.clip },
            scene,
          },
        }}
      />
      <span className="try-head">
        {/* Named as the scene's card numbers it, the one place to pick it. */}
        <strong>
          {attempt.version.split(" ")[0]} · {attempt.name}
        </strong>
        {picked && <span className="try-badge pick">App's pick</span>}
      </span>
      <span className="try-problem">The judge saw: {attempt.problem}</span>
    </li>
  );
}

/** Notices that scenes' starting pictures or clips started, back to back, read as one line:
 * "Making pictures for scenes 1-5" for five "Making scene N's starting picture." notices. The
 * joined notice keeps the first one's number; any other message is as it was. Whether a step
 * makes something again is told from what the scene had made by then. */
export function joinStarts(messages: Message[], multiAd: boolean): Message[] {
  const shown = new Set<string>();
  const joined: { message: Message; again: boolean; scenes: number[] }[] = [];
  for (const message of messages) {
    for (const file of message.attachments) {
      if (file.scene !== null)
        shown.add(
          `${attachmentAd(message, file)}:${file.kind === "picture" ? "starting_picture" : "clip"} ${file.scene}`,
        );
    }
    const step =
      isRoutineNotice(message) &&
      message.step?.state === "started" &&
      message.attachments.length === 0 &&
      !message.watch
        ? message.step
        : null;
    const again = step !== null && shown.has(`${messageAd(message)}:${step.kind} ${step.scene}`);
    const previous = joined[joined.length - 1];
    if (
      step !== null &&
      previous?.scenes.length &&
      messageAd(previous.message) === messageAd(message) &&
      previous.message.step!.kind === step.kind &&
      previous.again === again
    ) {
      previous.scenes.push(step.scene);
      continue;
    }
    joined.push({ message, again, scenes: step ? [step.scene] : [] });
  }
  return joined.map(({ message, again, scenes }) => {
    if (scenes.length < 2) return message;
    const what = message.step!.kind === "clip" ? "clips" : "pictures";
    const listed = sceneList([...new Set(scenes)].sort((a, b) => a - b));
    const ad = multiAd ? ` in ad ${messageAd(message)}` : "";
    return {
      ...message,
      text: `${again ? "Remaking" : "Making"} ${what} for scenes ${listed}${ad}`,
    };
  });
}

export function isRoutineNotice(message: Message): boolean {
  return (
    message.role === "notice" &&
    message.level !== "problem" &&
    !message.tries &&
    !message.other_product
  );
}

/** Consecutive routine notices share a list. Requests and tries keep their own place. */
export function groupNotices(messages: Message[]): (Message | Message[])[] {
  const grouped: (Message | Message[])[] = [];
  for (const message of messages) {
    const previous = grouped.at(-1);
    if (!isRoutineNotice(message)) grouped.push(message);
    else if (Array.isArray(previous)) previous.push(message);
    else grouped.push([message]);
  }
  return grouped;
}

/** Scene numbers as a reader says them: "1-5" for a run, else "2, 4". */
export function sceneList(scenes: number[]) {
  const run = scenes.every((scene, i) => i === 0 || scene === scenes[i - 1] + 1);
  return run ? `${scenes[0]}-${scenes[scenes.length - 1]}` : scenes.join(", ");
}

/** A notice's text. A long one, like every photo the page couldn't give, shows its first line
 * and the rest only when asked for, so it doesn't fill the chat. */
export function NoticeText({
  text,
  tone,
  onWatch,
  ownerCheck,
}: {
  text: string;
  tone: "needs-you" | "info";
  onWatch?: () => void;
  ownerCheck?: OwnerCheck | null;
}) {
  const [open, setOpen] = useState(false);
  const [first, ...rest] = text.split("\n");
  const line = onWatch ? (
    <button type="button" className="notice-watch" onClick={onWatch}>
      {first}
    </button>
  ) : (
    first
  );
  // A problem is told once it was on screen (pageLooks.ts); its words only tell two apart there.
  const seen = tone === "needs-you" && { "data-seen": "Problem notice", "data-seen-key": first };
  const checked = ownerCheck && <span>You checked it: looks {ownerCheck}.</span>;
  if (rest.length === 0) {
    return (
      <p role="status" className={`notice ${tone}`} {...seen}>
        {line}
        {checked}
      </p>
    );
  }
  return (
    <div role="status" className={`notice ${tone} notice-long`} {...seen}>
      <span>{line}</span>
      {checked}
      {open && <span className="notice-details">{rest.join("\n")}</span>}
      <button
        type="button"
        className="notice-toggle tap-area"
        onClick={() => setOpen((was) => !was)}
      >
        {open ? "Hide details" : "Show details"}
      </button>
    </div>
  );
}
