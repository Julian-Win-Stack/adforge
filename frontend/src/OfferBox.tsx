import { Fragment, useRef, type ReactNode } from "react";
import type { FounderVideo } from "./api";
import { FounderVideoTile } from "./FounderVideoTile";
import { CheckIcon } from "./icons";
import { offerLines, offerRow } from "./offerText";
import { offerSeen, type OfferPlace } from "./pageSeen";
import { useHalfOnScreen } from "./useHalfOnScreen";

const EMAIL = /([\w.+-]+@[\w-]+(?:\.[\w-]+)+)/;

/** Julian's note at the top of the box (ticket #2114): its first line bold, the rest quiet
 * running text, and an email address in it a link that writes to him. His video, when
 * there is one, stands at its left. */
function FounderNote({
  text,
  video,
  seenAs,
}: {
  text: string;
  video: FounderVideo | null;
  seenAs?: OfferPlace;
}) {
  const [first, ...rest] = offerLines(text);
  if (!first) return null;
  const words = (line: string) =>
    line.split(EMAIL).map((piece, index) =>
      index % 2 ? (
        <a key={index} className="tap-area" href={`mailto:${piece}`}>
          {piece}
        </a>
      ) : (
        piece
      ),
    );
  return (
    <div className="offer-box-founder">
      {video && <FounderVideoTile key={video.url} video={video} seenAs={seenAs} />}
      <div className="offer-box-founder-words">
        <strong className="offer-box-lead">{words(first)}</strong>
        {rest.map((line, index) => (
          <p key={index}>{words(line)}</p>
        ))}
      </div>
    </div>
  );
}

/** The founding offer as a shop sees it (spec #1544): Julian's note, the first line as its headline, each
 * other line as a ticked row (a bold lead over a quieter detail, split at "|"), the quiet
 * note under a thin rule, the main button with its words beside it, and the small print
 * whose {terms} is a link to the Terms. Every word comes from the server: none is written
 * here. */
export function OfferBox({
  founderNote,
  founderVideo = null,
  lines,
  note = "",
  button,
  buttonNote = "",
  smallPrint,
  termsUrl,
  onPress,
  busy = false,
  seenAs,
  top,
  beforeButton,
  afterButton,
}: {
  founderNote: string;
  /** Julian's video beside the note (ticket #2116). */
  founderVideo?: FounderVideo | null;
  lines: string[];
  note?: string;
  button: string;
  buttonNote?: string;
  smallPrint: string;
  termsUrl: string;
  /** What the button does; the Offer page's preview leaves it out. */
  onPress?: () => void;
  busy?: boolean;
  /** Where a shop sees this box, reported once it is half on screen (spec #1766); the Offer
   * page's preview leaves it out. */
  seenAs?: OfferPlace;
  /** Drawn first in the box: a sent ad's title and its Close (ticket #2115). */
  top?: ReactNode;
  /** Drawn just above the button: the pay link's email box (ticket #1989). */
  beforeButton?: ReactNode;
  /** Drawn just under the button: a shared ad's other way on (ticket #2085). */
  afterButton?: ReactNode;
}) {
  const box = useRef<HTMLDivElement>(null);
  useHalfOnScreen(box, seenAs !== undefined, () => {
    if (seenAs) offerSeen(seenAs, founderVideo);
  });
  const [headline, ...rest] = lines;
  const pieces = smallPrint.split("{terms}");
  return (
    <div ref={box} className="offer-box" data-area="Offer box">
      {top}
      <FounderNote text={founderNote} video={founderVideo} seenAs={seenAs} />
      {headline && <h3 className="offer-box-headline">{headline}</h3>}
      {rest.length > 0 && (
        <ul className="offer-box-rows">
          {rest.map((line, index) => {
            const { lead, detail } = offerRow(line);
            return (
              <li key={index}>
                <span className="offer-box-tick" aria-hidden="true">
                  <CheckIcon size={12} />
                </span>
                <span className="offer-box-row-words">
                  <strong className="offer-box-lead">{lead}</strong>
                  {detail && <span className="offer-box-detail">{detail}</span>}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {note.trim() && <p className="offer-box-note">{note}</p>}
      {beforeButton}
      <div className="offer-box-action">
        <button
          type="button"
          className="offer-box-button"
          disabled={busy}
          onClick={onPress}
          tabIndex={onPress ? undefined : -1}
        >
          {button}
        </button>
        {buttonNote.trim() && <span className="offer-box-button-note">{buttonNote}</span>}
      </div>
      {afterButton}
      {smallPrint.trim() && (
        <p className="offer-box-small-print">
          {pieces.map((piece, index) => (
            <Fragment key={index}>
              {index > 0 && (
                <a href={termsUrl} target="_blank" rel="noreferrer">
                  Terms
                </a>
              )}
              {piece}
            </Fragment>
          ))}
        </p>
      )}
    </div>
  );
}
