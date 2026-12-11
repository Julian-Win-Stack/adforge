import { type ReactNode, useState } from "react";
import type { IdeasWait, IdeasWaitPhoto, IdeasWaitState } from "./api";
import { CheckIcon } from "./icons";
import { ideasLateLine } from "./ownerWait";
import { clockText, useNow } from "./Working";

/** Seconds between photos that arrive in the same answer, so they pop in one after another. */
const PHOTO_STAGGER_SECONDS = 0.3;

/** What the app is doing while the first Ideas card is made, in four steps, each with what
 * it really found so far (spec #1567, Part A). A line, chip, number or picture shows only
 * when `wait` holds it; a step's mark follows its state alone. */
export function IdeasWaitSteps({ wait, since }: { wait: IdeasWait; since: string | null }) {
  const now = useNow();
  const started = since === null ? NaN : Date.parse(since);
  const seconds = Number.isNaN(started) ? null : (now - started) / 1000;
  const late = seconds === null ? null : ideasLateLine(seconds);
  const { page, text, photos, ideas } = wait;
  return (
    <div className="ideas-wait" role="group" aria-label="The agent's turn">
      {seconds !== null && (
        <span className="ideas-wait-clock" role="timer">
          {clockText(seconds)}
        </span>
      )}
      <ol className="ideas-wait-steps">
        <Step title="Opening your page" state={page.state}>
          {page.state === "active" && page.site && <Line live>{page.site}</Line>}
          {page.state === "done" && (page.name || page.site) && (
            <Line>
              {page.name ? (
                <>
                  <strong>{page.name}</strong>
                  {page.site && ` · ${page.site}`}
                </>
              ) : (
                page.site
              )}
            </Line>
          )}
        </Step>
        <Step title="Reading what it says" state={text.state}>
          {text.facts.length > 0 ? (
            <ul className="ideas-wait-facts">
              {text.facts.map((fact) => (
                <li key={fact} className="ideas-wait-fact">
                  {fact}
                </li>
              ))}
            </ul>
          ) : (
            text.state === "active" && <Line live>Name, price, description and reviews</Line>
          )}
        </Step>
        <Step title="Picking your photos" state={photos.state}>
          <PhotosLine state={photos.state} onPage={photos.on_page} picked={photos.picked} />
          {photos.shown.length > 0 && <Photos shown={photos.shown} />}
        </Step>
        <Step title="Writing three ideas" state={ideas.state}>
          {ideas.state === "active" && <Line live>From your page and your photos</Line>}
        </Step>
      </ol>
      {late && (
        <p className="ideas-wait-late" aria-live="polite">
          {late}
        </p>
      )}
    </div>
  );
}

function Step({
  title,
  state,
  children,
}: {
  title: string;
  state: IdeasWaitState;
  children?: ReactNode;
}) {
  return (
    <li
      className="ideas-wait-step"
      data-state={state}
      aria-current={state === "active" ? "step" : undefined}
    >
      <span className="ideas-wait-mark" aria-hidden="true">
        {state === "active" ? (
          <span className="ideas-wait-ring" />
        ) : state === "done" ? (
          <span className="ideas-wait-tick">
            <CheckIcon size={10} />
          </span>
        ) : (
          <span className="ideas-wait-dot" />
        )}
      </span>
      <span className="ideas-wait-title">{title}</span>
      <div className="ideas-wait-body" aria-live="polite">
        {children}
      </div>
    </li>
  );
}

/** One line under a step; `live` lines shimmer while their step works. */
function Line({ live = false, children }: { live?: boolean; children: ReactNode }) {
  return (
    <p className="ideas-wait-line" data-live={live}>
      {children}
    </p>
  );
}

const photosWord = (count: number) => (count === 1 ? "photo" : "photos");

function PhotosLine({
  state,
  onPage,
  picked,
}: {
  state: IdeasWaitState;
  onPage: number | null;
  picked: number | null;
}) {
  if (picked !== null) {
    return (
      <Line>
        Picked <b>{picked}</b>
        {onPage === null ? ` ${photosWord(picked)}` : ` of ${onPage}`}
      </Line>
    );
  }
  if (onPage !== null) {
    return (
      <Line live>
        <b>
          {onPage} {photosWord(onPage)}
        </b>{" "}
        on the page
      </Line>
    );
  }
  return state === "active" ? <Line live>Looking through the page</Line> : null;
}

/** The picked photos, each popping in as it arrives: those in the same answer one after
 * another. A photo's delay is set when it first shows and never changes. */
function Photos({ shown }: { shown: IdeasWaitPhoto[] }) {
  const [delays, setDelays] = useState<ReadonlyMap<string, number>>(() => new Map());
  const fresh = shown.filter(({ url }) => !delays.has(url));
  if (fresh.length > 0) {
    const next = new Map(delays);
    fresh.forEach(({ url }, order) => next.set(url, order * PHOTO_STAGGER_SECONDS));
    setDelays(next);
  }
  return (
    <div className="ideas-wait-photos">
      {shown.map((photo, index) => (
        <span
          key={photo.url}
          className="ideas-wait-photo"
          data-noted={photo.noted}
          style={{ animationDelay: `${delaySeconds(delays.get(photo.url))}s` }}
        >
          <img src={photo.url} alt={`Product photo ${index + 1}`} />
          {photo.noted && (
            <span className="ideas-wait-photo-tick" aria-hidden="true">
              <CheckIcon size={9} />
            </span>
          )}
        </span>
      ))}
    </div>
  );
}

/** A delay in seconds to one decimal, as CSS reads it. */
const delaySeconds = (seconds = 0) => Math.round(seconds * 10) / 10;
