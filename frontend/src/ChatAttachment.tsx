import type { ReactNode } from "react";
import type { Attachment, Message } from "./api";
import { FinishedAdTop } from "./FinishedAd";
import { attachmentAd } from "./scenes";
import { SoundIcon } from "./icons";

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

/** What a message carries: a picture shows, a sound plays, a video can be watched. A scene's
 * picture or clip shows its `label` under it, and a clip its starting picture (`cover`) until
 * played; a finished ad gets a card of its own with a way to download it. */
export function AttachmentView({
  attachment,
  role,
  label,
  cover,
  finishedLabel,
}: {
  attachment: Attachment;
  role: Message["role"];
  label: string | null;
  cover: string | undefined;
  finishedLabel: string | null;
}) {
  const described = role === "user" ? "Photo you attached" : "Picture the agent made";
  const labelled = (media: ReactNode) =>
    label === null ? (
      media
    ) : (
      <figure className="chat-media">
        {media}
        <figcaption title={label}>{label}</figcaption>
      </figure>
    );

  if (attachment.kind === "picture") {
    return labelled(
      <a href={attachment.url} target="_blank" rel="noreferrer">
        <img
          className="picture"
          src={attachment.url}
          alt={`${described} (${attachment.position})`}
          loading="lazy"
        />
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
  if (finishedLabel !== null) {
    return (
      <div className="finished-ad" role="group" aria-label={finishedLabel}>
        <FinishedAdTop url={attachment.url} label={finishedLabel} />
        <video
          className="video"
          controls
          playsInline
          src={attachment.url}
          aria-label="Video the agent made"
        />
      </div>
    );
  }
  return labelled(
    <video
      className="video"
      controls
      playsInline
      preload="metadata"
      poster={cover}
      src={attachment.url}
      aria-label="Video the agent made"
    />,
  );
}
