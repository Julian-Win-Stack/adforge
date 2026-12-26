import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  openSharedCardPage,
  openSharedLink,
  type OpenedLink,
  type SharedDownload as DownloadState,
} from "./api";
import { DownloadVideo } from "./DownloadVideo";
import { OfferBox } from "./OfferBox";
import { lockedDownloadPressed, sharedVideoTaken, viewerId } from "./pageSeen";

/** Download on a shared video's page (spec #2083). Nothing on a watch-only link. On an ad staff
 * sent to one shop, the file once that shop has a card; until then a press asks for the card, or
 * leads to making an ad free first. `beside` shares its row, and keeps its place under the video
 * whatever Download is. */
export function SharedDownload({
  code,
  video,
  download,
  onChanged,
  beside,
}: {
  code: string;
  video: string;
  download: DownloadState;
  /** The server gave another answer since the page opened: the video's address may differ too. */
  onChanged: (link: OpenedLink) => void;
  beside?: ReactNode;
}) {
  // Back from a card page left unfinished, the box is there again.
  const [asking, setAsking] = useState(download.card !== undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // The pressed Download goes, so the keyboard's place moves to the box.
  const box = useRef<HTMLDivElement>(null);
  const [pressed, setPressed] = useState(false);
  useEffect(() => {
    if (pressed) box.current?.focus();
  }, [pressed]);

  // Back from Stripe by the browser's own Back, the page is as it was left.
  useEffect(() => {
    const back = (event: PageTransitionEvent) => {
      if (event.persisted) setBusy(false);
    };
    window.addEventListener("pageshow", back);
    return () => window.removeEventListener("pageshow", back);
  }, []);

  async function addCard() {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const address = await openSharedCardPage(code, viewerId());
      if (address !== null) {
        window.location.assign(address);
        return;
      }
      // No card is asked for any more: one was added meanwhile, or the link was stopped.
      const now = await openSharedLink(code, viewerId());
      if (now) onChanged(now);
      else setError("This link doesn't work anymore. Ask whoever sent it for a new one.");
    } catch {
      setError("Couldn't open the card page. Try again in a minute.");
    }
    setBusy(false);
  }

  const alone = beside ? <div className="watch-actions">{beside}</div> : null;
  if (download.state === "none") return alone;
  if (download.state === "open")
    return (
      <>
        {download.line && (
          <p className="watch-said" role="status">
            {download.line}
          </p>
        )}
        <div className="watch-actions">
          <DownloadVideo
            className="watch-download"
            url={video}
            fileName="video.mp4"
            early
            onDownloaded={() => sharedVideoTaken(video)}
          />
          {beside}
        </div>
      </>
    );
  // They may just have paid, so nothing here lets them pay again.
  if (download.card === "unknown")
    return (
      <>
        {alone}
        <p className="watch-said" role="alert">
          Couldn't check your card. Reload the page in a minute.
        </p>
      </>
    );
  if (!asking)
    return (
      <div className="watch-actions">
        <button
          type="button"
          className="watch-download"
          onClick={() => {
            lockedDownloadPressed();
            setAsking(true);
            setPressed(true);
          }}
        >
          Download
        </button>
        {beside}
      </div>
    );
  const { box: offer, shop_link: shopLink } = download;
  return (
    <>
      {alone}
      <div ref={box} className="watch-offer" tabIndex={-1}>
        <OfferBox
          founderNote={offer.founder_note}
          lines={offer.lines}
          note={offer.note}
          button={offer.button}
          buttonNote={offer.button_note}
          smallPrint={offer.small_print}
          termsUrl={offer.terms_url}
          onPress={() => void addCard()}
          busy={busy}
          afterButton={
            <>
              {error && (
                <p role="alert" className="gate-error">
                  {error}
                </p>
              )}
              {shopLink && (
                <div className="watch-offer-other">
                  <span>or</span>
                  <a className="watch-offer-free" href={shopLink}>
                    Make your own ad free first
                  </a>
                </div>
              )}
            </>
          }
        />
      </div>
    </>
  );
}
