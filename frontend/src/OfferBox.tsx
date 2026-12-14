import { Fragment } from "react";
import { CheckIcon } from "./icons";
import { offerRow } from "./offerText";

/** The founding offer as a shop sees it (spec #1544): the first line as its headline, each
 * other line as a ticked row (a bold lead over a quieter detail, split at "|"), the quiet
 * note under a thin rule, the main button with its words beside it, and the small print
 * whose {terms} is a link to the Terms. Every word comes from the server: none is written
 * here. */
export function OfferBox({
  lines,
  note = "",
  button,
  buttonNote = "",
  smallPrint,
  termsUrl,
  onPress,
  busy = false,
}: {
  lines: string[];
  note?: string;
  button: string;
  buttonNote?: string;
  smallPrint: string;
  termsUrl: string;
  /** What the button does; the Offer page's preview leaves it out. */
  onPress?: () => void;
  busy?: boolean;
}) {
  const [headline, ...rest] = lines;
  const pieces = smallPrint.split("{terms}");
  return (
    <div className="offer-box">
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
