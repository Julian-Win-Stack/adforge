import { Fragment } from "react";

/** The founding offer as a shop sees it (spec #1544): the first line as its headline, the
 * other lines under it, the main button, and the small print as one quiet line whose
 * {terms} is a link to the Terms. Every word comes from the server: none is written here. */
export function OfferBox({
  lines,
  button,
  smallPrint,
  termsUrl,
  onPress,
  busy = false,
}: {
  lines: string[];
  button: string;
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
        <ul className="offer-box-lines">
          {rest.map((line, index) => (
            <li key={index}>{line}</li>
          ))}
        </ul>
      )}
      <button
        type="button"
        className="offer-box-button"
        disabled={busy}
        onClick={onPress}
        tabIndex={onPress ? undefined : -1}
      >
        {button}
      </button>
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
