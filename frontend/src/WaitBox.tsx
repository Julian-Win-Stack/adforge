import type { AdsStage, AdsWait } from "./api";
import type { ReactNode } from "react";
import { ADS_LATE_LINE, adsReadyMinutes, leftBehind, runsLate } from "./ownerWait";
import { clockText, useNow } from "./Working";

/** The four stages of making the picked ads, in order, as the owner reads them. */
export const STAGES: readonly { stage: AdsStage; label: string }[] = [
  { stage: "writing", label: "Writing the scenes" },
  { stage: "pictures", label: "Pictures" },
  { stage: "filming", label: "Filming" },
  { stage: "joining", label: "Joining" },
];

/** The head line: the told range for `ads` ads, the same for the whole wait, then the late
 * line once the clock passes the top of the range. */
export function waitHeadline(ads: number, seconds: number): string {
  const [low, high] = adsReadyMinutes(ads);
  if (runsLate(high, seconds)) return ADS_LATE_LINE;
  return ads === 1
    ? `Your ad takes about ${low} to ${high} minutes`
    : `Your ${ads} ads take about ${low} to ${high} minutes`;
}

/** The box's last line: the ready email when the server says one will come, else that the
 * ads keep being made while the owner is away. */
export function leaveLine(ads: number, email: string | null): string {
  if (email !== null) {
    return `You can close this tab. We'll email you at ${email} when ${
      ads === 1 ? "your ad is" : "your ads are"
    } ready.`;
  }
  return `You can close this tab. ${
    ads === 1 ? "Your ad keeps" : "Your ads keep"
  } being made and will be here when you come back.`;
}

/** A stage's words: the current one carries its count, joining only with more than one ad. */
export function stageText(wait: AdsWait, stage: AdsStage, label: string): string {
  if (stage !== wait.stage || stage === "writing" || wait.done === null || wait.of === null) {
    return label;
  }
  if (stage === "joining") {
    return wait.ads > 1 ? `${label} · ${wait.done} of ${wait.of} done` : label;
  }
  return `${label} · ${wait.done} of ${wait.of}`;
}

/** Whether two polls said the same wait, so the box doesn't redraw for an unchanged one. */
export function sameAdsWait(a: AdsWait | null, b: AdsWait | null): boolean {
  return (
    a === b ||
    (a !== null &&
      b !== null &&
      a.since === b.since &&
      a.ads === b.ads &&
      a.stage === b.stage &&
      a.done === b.done &&
      a.of === b.of &&
      a.email === b.email)
  );
}

/** The wait box (spec #1475): while the ads the owner picked are made for the first time, it
 * takes the place of the working row and says how long, where it is, and that they may leave.
 * Its clock counts from the pick, so a question typed meanwhile doesn't set it back. Far past
 * the top of the told range it gives way to `otherwise`, the usual working row. */
export function WaitBox({ wait, otherwise }: { wait: AdsWait; otherwise: ReactNode }) {
  const now = useNow();
  const seconds = (now - Date.parse(wait.since)) / 1000;
  // A round left far past its time is an ad nobody went on with: later work shows as usual.
  if (leftBehind(adsReadyMinutes(wait.ads)[1], seconds)) return otherwise;
  const current = STAGES.findIndex(({ stage }) => stage === wait.stage);
  const one = wait.ads === 1;
  const headline = waitHeadline(wait.ads, seconds);
  return (
    <div className="wait-box" role="group" aria-label="Your wait" data-seen="Wait box">
      <div className="wait-box-head">
        <p className="wait-box-title">{headline}</p>
        {/* Screen readers hear the change to the late line, not the range again. */}
        <p className="visually-hidden" aria-live="polite" aria-atomic="true">
          {headline === ADS_LATE_LINE ? headline : ""}
        </p>
        <span className="working-clock" role="timer">
          {clockText(seconds)}
        </span>
      </div>
      <p className="wait-box-reason">
        {one ? "Your ad is" : "Each ad is"} several filmed shots, and each shot is checked before it
        goes in.
      </p>
      <ol className="wait-box-stages">
        {STAGES.map(({ stage, label }, index) => (
          <li
            key={stage}
            className="wait-box-stage"
            data-state={index < current ? "done" : index === current ? "current" : "later"}
            aria-current={index === current ? "step" : undefined}
          >
            <span className="wait-box-bar" aria-hidden="true" />
            <span className="wait-box-stage-name">{stageText(wait, stage, label)}</span>
          </li>
        ))}
      </ol>
      <p className="wait-box-leave">{leaveLine(wait.ads, wait.email)}</p>
    </div>
  );
}
