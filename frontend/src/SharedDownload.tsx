import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  openSharedCardPage,
  openSharedLink,
  type OpenedLink,
  type SharedDownload as DownloadState,
} from "./api";
import { DownloadVideo } from "./DownloadVideo";
import { CloseIcon } from "./icons";
import { OfferBox } from "./OfferBox";
import { DOWNLOAD_ASKS } from "./offerText";
import { boxStep, lockedDownloadPressed, sharedVideoTaken, viewerId } from "./pageSeen";

/** Download on a shared video's page (spec #2083). None on a watch-only link, where one line leads
 * a shop that shared its own ad to the app when the server gives the way. On an ad staff sent to
 * one shop, the file once that shop has a card; until then a press asks for the card, or leads to
 * making an ad free first, and closing that box brings Download back. `beside` shares its row, and keeps its place under the video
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

  // The pressed button goes, Download or Close, so the keyboard's place moves to what comes.
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const [pressed, setPressed] = useState(false);
  useEffect(() => {
    if (pressed) (asking ? box : button).current?.focus();
  }, [pressed, asking]);

  function ask(open: boolean) {
    if (open) lockedDownloadPressed();
    else boxStep("card_closed");
    setError(null);
    setAsking(open);
    setPressed(true);
  }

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
  if (download.state === "none")
    return (
      <>
        {alone}
        {download.app_link && (
          <p className="watch-own">
            Is this your ad?{" "}
            <a className="gate-link" href={download.app_link}>
              Open AdForge to download it
            </a>
          </p>
        )}
      </>
    );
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
        <button ref={button} type="button" className="watch-download" onClick={() => ask(true)}>
          Download
        </button>
        {beside}
      </div>
    );
  const { box: offer, shop_link: shopLink } = download;
  const title = DOWNLOAD_ASKS[offer.kind];
  return (
    <>
      {alone}
      <div ref={box} className="watch-offer" role="group" aria-label={title} tabIndex={-1}>
        <OfferBox
          top={
            <div className="watch-offer-head">
              <h2>{title}</h2>
              <button
                type="button"
                className="icon-button tap-area"
                aria-label="Close"
                disabled={busy}
                onClick={() => ask(false)}
              >
                <CloseIcon size={14} />
              </button>
            </div>
          }
          founderNote={offer.founder_note}
          founderVideo={offer.video}
          lines={offer.lines}
          note={offer.note}
          button={offer.button}
          buttonNote={offer.button_note}
          smallPrint={offer.small_print}
          termsUrl={offer.terms_url}
          onPress={() => void addCard()}
          busy={busy}
          seenAs="sent_ad"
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
