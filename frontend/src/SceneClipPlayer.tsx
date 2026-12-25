import { useMemo, type RefObject } from "react";
import type { Caption } from "./api";
import { useSaveMenus } from "./downloadLock";
import { FullscreenFrame } from "./FullscreenFrame";
import { pictureLook, PlayThroughButton } from "./PlayThroughButton";
import { usePlayThrough } from "./usePlayThrough";
import { useSavedVideo } from "./useSavedVideo";

/** The browser owns caption timing, seeking and native fullscreen playback (including iOS). */
export function SceneClipPlayer({
  url,
  poster,
  captions,
  scene,
  label,
  autoPlay,
  video,
}: {
  url: string;
  poster: string | null;
  captions: Caption[];
  scene: number;
  label: string;
  autoPlay: boolean;
  video: RefObject<HTMLVideoElement | null>;
}) {
  const track = useMemo(() => captionTrack(captions), [captions]);
  const src = useSavedVideo(video, poster ? url : `${url}#t=0.1`, { save: true });
  const saveMenus = useSaveMenus("nofullscreen");
  const look = usePlayThrough(video, src ?? "");
  const picture = pictureLook(look);

  return (
    // The whole frame goes full screen so the browser keeps drawing the caption track.
    <FullscreenFrame
      video={video}
      name={`Watch scene ${scene} full screen`}
      className="scene-clip-player play-through-frame"
      whole
    >
      <video
        ref={video}
        src={src}
        poster={poster ?? undefined}
        className={picture.className}
        style={picture.style}
        controls={look.controls}
        {...saveMenus}
        playsInline
        autoPlay={autoPlay}
        preload="metadata"
        aria-label={label}
      >
        {captions.length > 0 && (
          <track
            key={track}
            kind="captions"
            label="Captions"
            src={track}
            default
            onLoad={(event) => {
              event.currentTarget.track.mode = "showing";
            }}
          />
        )}
      </video>
      <PlayThroughButton look={look} />
    </FullscreenFrame>
  );
}

function timestamp(seconds: number): string {
  const ms = Math.round(Math.max(0, seconds) * 1000);
  const hours = Math.floor(ms / 3_600_000);
  const minutes = Math.floor((ms % 3_600_000) / 60_000);
  const whole = Math.floor((ms % 60_000) / 1000);
  return `${[hours, minutes, whole].map((part) => String(part).padStart(2, "0")).join(":")}.${String(ms % 1000).padStart(3, "0")}`;
}

function captionTrack(captions: Caption[]): string {
  const cues = captions.map(({ start, end, text }) => {
    // Caption words are plain text, never WebVTT markup.
    const escaped = text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
    return `${timestamp(start)} --> ${timestamp(end)} line:75% position:50% align:center size:90%\n${escaped}\n`;
  });
  return `data:text/vtt;charset=utf-8,${encodeURIComponent(`WEBVTT\n\n${cues.join("\n")}`)}`;
}
