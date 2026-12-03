import { useEffect, useState, type CSSProperties } from "react";
import type { DrawingPicture } from "./api";
import { elapsedAt, picturePercent, type TimedPicture } from "./pictureProgress";

function pictureBox({ width, height }: DrawingPicture): CSSProperties {
  // The image's limits include its one-pixel border.
  const scale = Math.min(1, (220 - 2) / width, (280 - 2) / height);
  const boxWidth = width * scale + 2;
  const boxHeight = height * scale + 2;
  return { width: boxWidth, aspectRatio: `${boxWidth} / ${boxHeight}` };
}

function PictureGlow({ percent, previous = percent }: { percent: number; previous?: number }) {
  const fill = {
    "--picture-progress": `${percent}%`,
    "--picture-progress-previous": `${previous}%`,
  } as CSSProperties;
  return (
    <>
      <div className="picture-progress-fill" style={fill} />
      <div className="picture-progress-sweep" />
      <div className="picture-progress-label">
        <b>{percent}%</b>
        <span>Making the picture</span>
      </div>
    </>
  );
}

export function PictureProgressFrames({
  active,
  departing,
  onDeparted,
}: {
  active: readonly TimedPicture[];
  departing: readonly TimedPicture[];
  onDeparted: (key: string) => void;
}) {
  const [now, setNow] = useState(0);
  const drawing = active.length > 0;
  useEffect(() => {
    if (!drawing) return;
    const timer = setInterval(() => setNow(performance.now()), 150);
    return () => clearInterval(timer);
  }, [drawing]);

  return (
    <div className="picture-progress-frames">
      {[...active, ...departing].map((picture) => {
        const leaving = departing.includes(picture);
        const elapsed = leaving ? picture.elapsed_seconds : elapsedAt(picture, now);
        const percent = picturePercent(elapsed, picture.usual_seconds);
        return (
          <figure
            className="chat-media picture-progress-figure"
            key={picture.key}
            aria-hidden={leaving || undefined}
            data-leaving={leaving || undefined}
            onAnimationEnd={(event) => {
              if (leaving && event.target === event.currentTarget) onDeparted(picture.key);
            }}
          >
            <div
              className="picture-progress"
              style={pictureBox(picture)}
              role={leaving ? undefined : "progressbar"}
              aria-label={leaving ? undefined : "Making the picture"}
              aria-valuenow={leaving ? undefined : percent}
              aria-valuetext={leaving ? undefined : `about ${percent} percent`}
            >
              <PictureGlow percent={percent} />
            </div>
            {picture.caption !== null && (
              <figcaption title={picture.caption}>{picture.caption}</figcaption>
            )}
          </figure>
        );
      })}
    </div>
  );
}

export function ArrivingPicture({
  url,
  alt,
  picture,
}: {
  url: string;
  alt: string;
  picture: DrawingPicture;
}) {
  const [loaded, setLoaded] = useState(false);
  const [settled, setSettled] = useState(false);
  return (
    <a
      className="picture-arrival"
      href={url}
      target="_blank"
      rel="noreferrer"
      style={pictureBox(picture)}
      data-revealing={loaded && !settled}
    >
      <img
        className="picture"
        src={url}
        alt={alt}
        onLoad={() => setLoaded(true)}
        onError={() => setSettled(true)}
        onAnimationEnd={() => setSettled(true)}
      />
      {!settled && (
        <div className="picture-progress picture-progress-complete" aria-hidden="true">
          <PictureGlow
            percent={100}
            previous={picturePercent(picture.elapsed_seconds, picture.usual_seconds)}
          />
        </div>
      )}
    </a>
  );
}
