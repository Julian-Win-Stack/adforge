import { useRef, type ComponentProps, type ReactNode } from "react";
import type { Attachment, DrawingPicture, Message, OwnerFootage } from "./api";
import { useSaveMenus } from "./downloadLock";
import { AdReady } from "./FinishedAd";
import {
  clipFixName,
  clipFixTitle,
  MarkClipFix,
  type ClipFixAction,
  type OpenMarkFix,
} from "./MarkClipFix";
import { ArrivingPicture } from "./PictureProgress";
import { attachmentAd } from "./scenes";
import { SoundIcon } from "./icons";
import { FullscreenFrame } from "./FullscreenFrame";
import { usePreloadWhenNear } from "./nearScreen";
import { pictureLook, PlayThroughButton } from "./PlayThroughButton";
import { usePlayThrough } from "./usePlayThrough";
import { useSavedVideo } from "./useSavedVideo";

/** What a picture or clip is shown as: its scene and what it is ("Scene 3 picture", "Scene 3
 * clip"), never its version label, which can hold the instruction it was made from; or, for the old and new version a failed fix check shows side by side, which is which. The
 * check's notice carries them with no scene, so the scene's card keeps its newest: the scene is
 * the suggested note's, and the old one comes first. Null for any other file. */
export function attachmentLabel(
  message: Message,
  attachment: Attachment,
  index: number,
  multiAd: boolean,
) {
  const prefix = multiAd ? `Ad ${attachmentAd(message, attachment)} · ` : "";
  if (attachment.note_scene) return `${prefix}Scene ${attachment.note_scene}`;
  if (attachment.scene !== null) {
    const what = { picture: " picture", video: " clip", sound: "" }[attachment.kind];
    return `${prefix}Scene ${attachment.scene}${what}`;
  }
  const pair = message.role === "notice" && message.suggested_note !== null;
  if (!pair || message.attachments.length !== 2) return null;
  return `${prefix}Scene ${message.suggested_note!.scene} · ${index === 0 ? "old" : "new"}`;
}

export function attachmentFix(
  message: Message,
  attachment: Attachment,
  label: string | null,
  open: OpenMarkFix,
  adLabel?: string,
): ClipFixAction | undefined {
  // The sent list identifies saved clips after their scene has left the plan.
  const savedClip = attachment.sent != null;
  const scene = attachment.scene ?? (savedClip ? message.suggested_note?.scene : undefined);
  const step = message.step;
  if (
    attachment.kind !== "video" ||
    attachment.finished_ad ||
    message.role === "user" ||
    (scene === undefined && !savedClip) ||
    (step?.state === "started" && step.kind === "clip" && step.scene === scene)
  )
    return;
  return {
    open,
    source: {
      label: clipFixTitle(label ?? clipFixName(scene, adLabel), attachment.version),
      url: attachment.url,
      video: { message: message.seq, position: attachment.position },
      scene,
    },
  };
}

/** Seconds as a clock reads them: 0:12, 1:03.5. */
function clock(seconds: number) {
  const tenths = Math.round(seconds * 10);
  const whole = Math.floor(tenths / 10);
  const rest = tenths % 10 ? `.${tenths % 10}` : "";
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}${rest}`;
}

/** The kept part in plain words: "middle" as it comes, "center" as "middle", and a
 * fraction across the picture (0 left, 1 right) as its side. */
function partWords(part: string | number) {
  const words = String(part).trim();
  if (/^cent(er|re)$/i.test(words)) return "middle";
  const across = Number(words);
  if (words === "" || Number.isNaN(across)) return words || "middle";
  return across < 1 / 3 ? "left side" : across > 2 / 3 ? "right side" : "middle";
}

/** An owner footage clip in the owner's words: "Your video 1 · 0:12 to 0:14 · middle of the
 * picture · sound off". */
export function ownerFootageLine({ video, start, end, part, sound }: OwnerFootage) {
  const kept = /picture/i.test(part) ? part : `${partWords(part)} of the picture`;
  return [
    `Your video ${video}`,
    `${clock(start)} to ${clock(end)}`,
    kept,
    `sound ${sound ? "on" : "off"}`,
  ].join(" · ");
}

/** What a message carries: a picture shows, a sound plays, a video can be watched. A scene's
 * picture or clip shows its `label` under it, and a clip its starting picture (`cover`) until
 * played; a finished ad is drawn by the chat as a small card (`finished`) that opens the ads
 * panel. */
export function AttachmentView({
  attachment,
  role,
  label,
  cover,
  finished = null,
  arriving,
  markFix,
}: {
  attachment: Attachment;
  role: Message["role"];
  label: string | null;
  cover: string | undefined;
  finished?: Omit<ComponentProps<typeof AdReady>, "attachment"> | null;
  arriving?: DrawingPicture;
  markFix?: ClipFixAction;
}) {
  const player = useRef<HTMLVideoElement>(null);
  // A clip with its starting picture shows that and loads only when played; one without
  // loads its first frame once it comes near the screen (spec #1404).
  const nearPreload = usePreloadWhenNear(player);
  // A finished ad shows as a card with its own first frame, not this player.
  const src = useSavedVideo(
    player,
    attachment.kind === "video" && !finished ? attachment.url : "",
    {
      save: true,
    },
  );
  const saveMenus = useSaveMenus();
  const look = usePlayThrough(player, src ?? "");
  const picture = pictureLook(look);
  const described = role === "user" ? "Photo you attached" : "Picture the agent made";
  const footage =
    attachment.sent && "owner_footage" in attachment.sent
      ? ownerFootageLine(attachment.sent.owner_footage)
      : null;
  const labelled = (media: ReactNode) =>
    label === null && footage === null ? (
      media
    ) : (
      <figure className="chat-media" data-thing={label ?? undefined}>
        {media}
        {footage === null ? (
          <figcaption title={label!}>{label}</figcaption>
        ) : (
          <figcaption className="with-footage">
            {label !== null && (
              <span className="chat-media-name" title={label}>
                {label}
              </span>
            )}
            <span>{footage}</span>
          </figcaption>
        )}
      </figure>
    );

  if (attachment.kind === "picture") {
    const alt = `${described} (${attachment.position})`;
    if (arriving)
      return labelled(<ArrivingPicture url={attachment.url} alt={alt} picture={arriving} />);
    return labelled(
      <a href={attachment.url} target="_blank" rel="noreferrer">
        <img className="picture" src={attachment.url} alt={alt} loading="lazy" />
      </a>,
    );
  }
  if (attachment.kind === "sound") {
    return labelled(
      <div className="sound">
        <span className="sound-mark">
          <SoundIcon />
        </span>
        <audio controls src={attachment.url} aria-label="Sound the agent made" />
      </div>,
    );
  }
  if (finished !== null) return <AdReady attachment={attachment} {...finished} />;
  const clip = labelled(
    <FullscreenFrame
      video={player}
      name={`Watch ${label ?? "this video"} full screen`}
      className="play-through-frame"
    >
      <video
        ref={player}
        className={`video ${picture.className}`}
        style={picture.style}
        controls={look.controls}
        {...(role === "user" ? {} : saveMenus)}
        playsInline
        preload={cover ? "none" : nearPreload}
        poster={cover}
        src={src}
        aria-label="Video the agent made"
      />
      <PlayThroughButton look={look} />
    </FullscreenFrame>,
  );
  return markFix ? (
    <div className="clip-with-mark">
      {clip}
      <MarkClipFix action={markFix} player={player} />
    </div>
  ) : (
    clip
  );
}
