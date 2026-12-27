import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
} from "react";
import { isVideoFile } from "./api";
import { CloseIcon, PlayIcon } from "./icons";

/** The photo formats the app takes: what the models can read. */
export const PHOTO_TYPES = ["image/jpeg", "image/png", "image/webp", "image/gif"];

/** The file formats accepted by the chat and scene notes. */
export const ATTACHMENT_TYPES = [...PHOTO_TYPES, "video/mp4", "video/quicktime", "video/webm"];

/** The files of a drop the app can take, and a sentence naming the ones it leaves out. */
export function droppedAttachments(files: Iterable<File>): {
  usable: File[];
  leftOut: string | null;
} {
  const all = Array.from(files);
  const usable = all.filter((file) => ATTACHMENT_TYPES.includes(file.type));
  const others = all.filter((file) => !usable.includes(file)).map((file) => file.name);
  const leftOut =
    others.length === 0
      ? null
      : `${others.join(", ")} ${others.length === 1 ? "isn't a photo or video" : "aren't photos or videos"} the app can use (JPG, PNG, WebP, GIF, MP4, MOV or WebM).`;
  return { usable, leftOut };
}

/** Whether a drag carries files, which is all a drop on a box takes. */
export function dragsFiles(event: DragEvent) {
  return Array.from(event.dataTransfer?.types ?? []).includes("Files");
}

/** The photos a paste carries, such as one copied from a web page. A paste of photos alone
 * doesn't also land in the box it was pasted into; one that carries text too pastes its
 * text as well. */
export function pastedPhotos(event: ClipboardEvent): File[] {
  const pictures = Array.from(event.clipboardData.files).filter((file) =>
    PHOTO_TYPES.includes(file.type),
  );
  if (pictures.length > 0 && !event.clipboardData.getData("text")) event.preventDefault();
  return pictures;
}

/** The photos and videos a paste carries, as the chat box takes them. Like `pastedPhotos`,
 * a paste of files alone doesn't also land in the box. */
export function pastedAttachments(event: ClipboardEvent): File[] {
  const files = Array.from(event.clipboardData.files).filter((file) =>
    ATTACHMENT_TYPES.includes(file.type),
  );
  if (files.length > 0 && !event.clipboardData.getData("text")) event.preventDefault();
  return files;
}

/** A photo waiting to be sent: one the owner added, or one they sent with a paste the app
 * couldn't use, which is on the server already. */
export type Photo = { name: string; file: File } | { name: string; url: string };

export function attachmentPreviewUrl(file: File) {
  try {
    return URL.createObjectURL(file);
  } catch {
    // Without a picture of it, the photo shows by its name.
    return null;
  }
}

/** The picture from a pending attachment, named by its file. A video stays on its first frame. */
export function AttachmentPreview({ file }: { file: File }) {
  const [failed, setFailed] = useState<File | null>(null);
  const [decoded, setDecoded] = useState<File | null>(null);
  const media = useCallback(
    (node: HTMLImageElement | HTMLVideoElement | null) => {
      if (!node) return;
      const url = attachmentPreviewUrl(file);
      if (!url) {
        setFailed(file);
        return;
      }
      node.src = url;
      return () => URL.revokeObjectURL(url);
    },
    [file],
  );
  const name = file.name;
  if (failed === file) {
    return (
      <span
        className="attachment-preview attachment-preview-name"
        role="img"
        aria-label={name}
        title={name}
      >
        {name}
      </span>
    );
  }
  if (isVideoFile(file)) {
    return (
      <span className="attachment-preview" role="img" aria-label={name} title={name}>
        <video
          ref={media}
          preload="auto"
          muted
          playsInline
          aria-hidden="true"
          onLoadedData={() => setDecoded(file)}
          onError={() => setFailed(file)}
        />
        {decoded === file ? (
          <span className="attachment-preview-play">
            <PlayIcon />
          </span>
        ) : (
          <span className="attachment-preview-name">{name}</span>
        )}
      </span>
    );
  }
  return (
    <img
      className="attachment-preview"
      ref={media}
      alt={name}
      title={name}
      onError={() => setFailed(file)}
    />
  );
}

/** A photo shown small while it waits to be sent, named `label` (its name by default). The
 * picture made of a file in memory is let go once it is taken away. */
export function Thumb({
  photo,
  label = photo.name,
  onRemove,
  previewUrl,
}: {
  photo: Photo;
  label?: string;
  onRemove: (() => void) | null;
  previewUrl?: string | null;
}) {
  const picture = useRef<HTMLImageElement>(null);
  const file = previewUrl === undefined && "file" in photo ? photo.file : null;
  useEffect(() => {
    if (file === null) return;
    const made = attachmentPreviewUrl(file);
    if (made && picture.current) picture.current.src = made;
    return () => {
      if (made) URL.revokeObjectURL(made);
    };
  }, [file]);
  return (
    <figure className="photo-thumb" data-said="A picked photo">
      <img
        ref={picture}
        src={previewUrl ?? ("url" in photo ? photo.url : undefined)}
        alt={label}
        title={photo.name}
      />
      {onRemove && (
        <button
          type="button"
          className="tap-area"
          data-said="Remove a picked photo"
          aria-label={`Remove ${photo.name}`}
          onClick={onRemove}
        >
          <CloseIcon />
        </button>
      )}
    </figure>
  );
}
