import { useEffect, useId, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { createPortal } from "react-dom";
import type { FixesRequest, FixVideo, SceneTime } from "./api";
import { useSaveMenus } from "./downloadLock";
import { useAskAgain } from "./previewCopy";
import { clock } from "./FinishedAd";
import { CloseIcon, ImageIcon, PlayIcon } from "./icons";
import { MarkFixBoxes, MarkFixBoxMarks, MAX_MARK_FIX_BOXES, type MarkFixBox } from "./MarkFixBoxes";
import { pictureArea } from "./markedVideoBoxes";
import { useUnsentWork } from "./newVersion";
import { sceneAt, stepTime, timelineParts } from "./markFixTimeline";
import { attachmentPreviewUrl, pastedPhotos, PHOTO_TYPES, Thumb } from "./photos";
import { MOST_NOTE_PHOTOS } from "./sceneWork";
import { enterActs } from "./enterKey";
import { isTouchScreen } from "./touchScreen";

export type MarkFixSource = {
  label: string;
  url: string;
  video: FixVideo;
  sceneTimes: readonly SceneTime[];
  initialTime?: number;
  scene?: number;
};

type MarkFixPhoto = { file: File; url: string | null };
type MarkedFix = FixesRequest["fixes"][number] & {
  id: number;
  preview: HTMLCanvasElement | null;
  photos: MarkFixPhoto[];
};
const MOST_FIXES = 10;
const FOCUSABLE = 'button:not(:disabled), textarea:not(:disabled), [tabindex="0"]';

export function MarkFixPanel({
  source,
  trigger,
  onClose,
  onSend,
}: {
  source: MarkFixSource;
  trigger: HTMLButtonElement;
  onClose: () => void;
  onSend: (fixes: FixesRequest, photos: File[], photoFixes: number[]) => Promise<void>;
}) {
  const labelId = useId();
  const leaveId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const leave = useRef<HTMLDivElement>(null);
  const keepMarking = useRef<HTMLButtonElement>(null);
  const beforeConfirm = useRef<HTMLElement | null>(null);
  const player = useRef<HTMLVideoElement>(null);
  const lastAt = useRef(source.initialTime ?? 0);
  const picker = useRef<HTMLInputElement>(null);
  const noteBox = useRef<HTMLTextAreaElement>(null);
  const photoPreviews = useRef(new Set<string>());
  const nextId = useRef(0);
  const sendingNow = useRef(false);
  const saveMenus = useSaveMenus();
  useAskAgain(player, source.url);
  const [at, setAt] = useState(source.initialTime ?? 0);
  const [duration, setDuration] = useState(source.sceneTimes.at(-1)?.end ?? 0);
  const [shape, setShape] = useState<string>();
  const [playing, setPlaying] = useState(false);
  const [seeking, setSeeking] = useState(false);
  const [words, setWords] = useState("");
  const [drawingBoxes, setDrawingBoxes] = useState(true);
  const [boxes, setBoxes] = useState<MarkFixBox[]>([]);
  const [shownBoxes, setShownBoxes] = useState<readonly MarkFixBox[]>([]);
  const [draftPhotos, setDraftPhotos] = useState<MarkFixPhoto[]>([]);
  const [marked, setMarked] = useState<MarkedFix[]>([]);
  const [confirming, setConfirming] = useState(false);
  const [sending, setSending] = useState(false);
  const [failed, setFailed] = useState(false);
  const unsent =
    marked.length > 0 || words.trim().length > 0 || boxes.length > 0 || draftPhotos.length > 0;
  useUnsentWork(unsent);
  const atLimit = marked.length >= MOST_FIXES;
  const typedNotAdded = words.trim().length > 0;
  const canAdd = !sending && !seeking && !atLimit && typedNotAdded;
  const waitingForAdd = marked.length > 0 && typedNotAdded;
  const photosFull = draftPhotos.length >= MOST_NOTE_PHOTOS;
  const scene = source.scene ?? sceneAt(source.sceneTimes, at);

  useEffect(() => {
    const modal = dialog.current;
    if (!modal) return;
    if (typeof modal.showModal === "function") modal.showModal();
    else modal.setAttribute("open", "");
    closeButton.current?.focus();
    return () => {
      if (typeof modal.close === "function") modal.close();
      else modal.removeAttribute("open");
      if (trigger.isConnected) trigger.focus({ preventScroll: true });
    };
  }, [trigger]);

  useEffect(() => {
    if (confirming) keepMarking.current?.focus();
    else if (beforeConfirm.current) {
      beforeConfirm.current.focus();
      beforeConfirm.current = null;
    }
  }, [confirming]);

  useEffect(() => {
    const urls = photoPreviews.current;
    return () => {
      for (const url of urls) URL.revokeObjectURL(url);
      urls.clear();
    };
  }, []);

  useEffect(() => {
    if (!unsent) return;
    const beforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", beforeUnload);
    return () => window.removeEventListener("beforeunload", beforeUnload);
  }, [unsent]);

  function requestClose() {
    if (sendingNow.current || confirming) return;
    if (!unsent) {
      onClose();
      return;
    }
    player.current?.pause();
    beforeConfirm.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : closeButton.current;
    setConfirming(true);
  }

  function readTime() {
    const video = player.current;
    if (!video) return;
    const time = video.currentTime;
    if (time !== lastAt.current) {
      lastAt.current = time;
      clearBoxes();
    }
    setAt(time);
  }

  function clearBoxes() {
    setBoxes((draft) => (draft.length ? [] : draft));
    setShownBoxes((shown) => (shown.length ? [] : shown));
  }

  function readMetadata() {
    const video = player.current;
    if (!video) return;
    if (Number.isFinite(video.duration)) {
      setDuration(video.duration);
      video.currentTime = Math.min(source.initialTime ?? 0, video.duration);
      readTime();
    }
    if (video.videoWidth && video.videoHeight) setShape(`${video.videoWidth}/${video.videoHeight}`);
  }

  function seek(time: number, show: readonly MarkFixBox[] = []) {
    const video = player.current;
    if (!video || duration <= 0) return;
    video.pause();
    clearBoxes();
    video.currentTime = Math.max(0, Math.min(time, duration));
    setSeeking(video.seeking);
    readTime();
    setShownBoxes(show);
  }

  function togglePlayback() {
    const video = player.current;
    if (!video) return;
    if (video.paused) void video.play()?.catch(() => undefined);
    else video.pause();
  }

  function keyDown(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.defaultPrevented) return;
    if (event.key === "Escape") {
      event.preventDefault();
      if (confirming) setConfirming(false);
      else requestClose();
    } else if (event.key === "Tab") {
      const controls = (confirming ? leave.current : dialog.current)?.querySelectorAll<HTMLElement>(
        FOCUSABLE,
      );
      const first = controls?.[0];
      const last = controls?.[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last?.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first?.focus();
      }
    } else if (
      event.key === " " &&
      !confirming &&
      !(event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLButtonElement)
    ) {
      event.preventDefault();
      togglePlayback();
    }
  }

  function addPhotos(files: File[]) {
    if (atLimit || sendingNow.current) return;
    const pictures = files
      .filter((file) => PHOTO_TYPES.includes(file.type))
      .slice(0, MOST_NOTE_PHOTOS - draftPhotos.length);
    if (!pictures.length) return;
    const added = pictures.map((file) => {
      const url = attachmentPreviewUrl(file);
      if (url) photoPreviews.current.add(url);
      return { file, url };
    });
    setDraftPhotos([...draftPhotos, ...added]);
  }

  function releasePhotos(pictures: readonly MarkFixPhoto[]) {
    for (const { url } of pictures) {
      if (url && photoPreviews.current.delete(url)) URL.revokeObjectURL(url);
    }
  }

  function addFix() {
    const video = player.current;
    if (!video || video.seeking || !words.trim() || atLimit || sendingNow.current) return;
    video.pause();
    const fix: MarkedFix = {
      id: ++nextId.current,
      at: video.currentTime,
      words,
      boxes,
      preview: snapshot(video),
      photos: draftPhotos,
    };
    setMarked((items) => [...items, fix].sort((left, right) => left.at - right.at));
    setWords("");
    clearBoxes();
    setDraftPhotos([]);
    noteBox.current?.focus();
  }

  async function sendFixes() {
    if (sendingNow.current || marked.length === 0 || words.trim()) return;
    sendingNow.current = true;
    setSending(true);
    setFailed(false);
    player.current?.pause();
    try {
      const pictures = marked.flatMap((fix, index) =>
        fix.photos.map(({ file }) => ({ file, fix: index + 1 })),
      );
      await onSend(
        {
          video: source.video,
          fixes: marked.map(({ at, words, boxes }) => ({ at, words, boxes })),
        },
        pictures.map(({ file }) => file),
        pictures.map(({ fix }) => fix),
      );
      onClose();
    } catch {
      sendingNow.current = false;
      setSending(false);
      setFailed(true);
    }
  }

  return createPortal(
    <dialog
      ref={dialog}
      className="mark-fix-dialog"
      data-area="Mark a fix panel"
      aria-labelledby={labelId}
      aria-modal="true"
      onCancel={(event) => {
        event.preventDefault();
        requestClose();
      }}
      onKeyDown={keyDown}
      onClick={(event) => {
        if (event.target === event.currentTarget) requestClose();
      }}
    >
      <div className="mark-fix-sheet" inert={confirming}>
        <section className="mark-fix-video-area" aria-label="Mark a moment">
          <h2 id={labelId}>{source.label}</h2>
          <div className="mark-fix-frame" style={shape ? { aspectRatio: shape } : undefined}>
            <video
              ref={player}
              src={source.url}
              preload="auto"
              playsInline
              aria-label="Video to mark"
              {...saveMenus}
              onLoadedMetadata={readMetadata}
              onTimeUpdate={readTime}
              onSeeking={() => setSeeking(true)}
              onSeeked={() => {
                readTime();
                setSeeking(false);
              }}
              onPlay={() => {
                clearBoxes();
                setPlaying(true);
              }}
              onPause={() => setPlaying(false)}
              onEnded={() => setPlaying(false)}
            />
            <MarkFixBoxes
              player={player}
              enabled={drawingBoxes && !seeking && !sending}
              boxes={boxes}
              shown={seeking ? [] : shownBoxes}
              onStart={() => {
                player.current?.pause();
                setShownBoxes([]);
              }}
              onBox={(box) => {
                setBoxes((draft) => (draft.length < MAX_MARK_FIX_BOXES ? [...draft, box] : draft));
              }}
            />
          </div>
          <div className="mark-fix-controls">
            <button
              className="mark-fix-play tap-area"
              type="button"
              aria-label={playing ? "Pause" : "Play"}
              onClick={togglePlayback}
            >
              {playing ? (
                <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                  <path fill="currentColor" d="M4 3h3v10H4zm5 0h3v10H9z" />
                </svg>
              ) : (
                <PlayIcon size={15} />
              )}
            </button>
            <button
              className="mark-fix-step tap-area"
              type="button"
              aria-label="Back a tenth of a second"
              onClick={() => seek(stepTime(player.current?.currentTime ?? at, -1, duration))}
            >
              ‹
            </button>
            <button
              className="mark-fix-step tap-area"
              type="button"
              aria-label="Forward a tenth of a second"
              onClick={() => seek(stepTime(player.current?.currentTime ?? at, 1, duration))}
            >
              ›
            </button>
            <MarkFixTrack
              times={source.sceneTimes}
              at={at}
              duration={duration}
              marked={marked}
              onSeek={seek}
            />
            <span className="mark-fix-clock">
              {clock(at)} / {clock(duration)}
            </span>
          </div>
        </section>
        <section className="mark-fix-sidebar" aria-label="Fixes">
          <header>
            <h3>{marked.length ? `Fixes · ${marked.length}` : "Fixes"}</h3>
            <button
              type="button"
              className="mark-fix-send tap-area"
              onClick={() => void sendFixes()}
              disabled={sending || marked.length === 0 || typedNotAdded}
            >
              {sending
                ? "Sending…"
                : marked.length
                  ? `Send ${marked.length} ${marked.length === 1 ? "fix" : "fixes"}`
                  : "Send fixes"}
            </button>
            <button
              ref={closeButton}
              className="mark-fix-close tap-area"
              type="button"
              aria-label="Close Mark a fix"
              onClick={requestClose}
              disabled={sending}
            >
              <CloseIcon size={13} />
            </button>
          </header>
          {waitingForAdd && <p className="mark-fix-header-note">Add your note first, then send.</p>}
          {failed && (
            <p className="mark-fix-header-note" role="alert">
              Couldn’t send your fixes. Try again.
            </p>
          )}
          {marked.length > 0 ? (
            <ol className="mark-fix-list" aria-label="Marked fixes">
              {marked.map((fix) => {
                const number = source.scene ?? sceneAt(source.sceneTimes, fix.at);
                return (
                  <li className="mark-fix-row" key={fix.id}>
                    <button
                      type="button"
                      className="mark-fix-jump"
                      data-said="A marked fix"
                      onClick={() => seek(fix.at, fix.boxes)}
                    >
                      <span className="mark-fix-thumbnail" aria-hidden="true">
                        <span
                          className="mark-fix-thumbnail-picture"
                          style={thumbnailPicture(fix.preview)}
                        >
                          <span
                            ref={(frame) => {
                              if (frame && fix.preview) frame.replaceChildren(fix.preview);
                            }}
                          />
                          <MarkFixBoxMarks boxes={fix.boxes} />
                        </span>
                      </span>
                      <span className="mark-fix-words">
                        <span className="mark-fix-row-time">
                          {number === null ? clock(fix.at) : `Scene ${number} · ${clock(fix.at)}`}
                        </span>
                        {fix.words}
                        {fix.photos.length > 0 && (
                          <span className="mark-fix-photo-count">
                            {fix.photos.length} {fix.photos.length === 1 ? "picture" : "pictures"}
                          </span>
                        )}
                      </span>
                    </button>
                    <button
                      type="button"
                      className="mark-fix-remove tap-area"
                      data-said="Remove a marked fix"
                      aria-label={`Remove fix: ${fix.words}`}
                      onClick={() => {
                        releasePhotos(fix.photos);
                        setMarked((items) => items.filter(({ id }) => id !== fix.id));
                      }}
                      disabled={sending}
                    >
                      <CloseIcon size={12} />
                    </button>
                  </li>
                );
              })}
            </ol>
          ) : (
            <p className="mark-fix-empty">Pause where something is wrong and say what to change.</p>
          )}
          <div className="mark-fix-note">
            <span className="mark-fix-chip">
              {source.scene !== undefined
                ? `Scene ${source.scene} · ${clock(at)}`
                : `${clock(at)}${scene === null ? "" : ` · Scene ${scene}`}`}
            </span>
            <textarea
              ref={noteBox}
              aria-label="What should change here?"
              placeholder="What should change here?"
              value={words}
              maxLength={800}
              disabled={sending || atLimit}
              onChange={(event) => {
                player.current?.pause();
                setWords(event.target.value);
              }}
              onKeyDown={(event) => {
                if (!enterActs(event)) return;
                event.preventDefault();
                if (canAdd) addFix();
              }}
              onPaste={(event) => addPhotos(pastedPhotos(event))}
            />
            {draftPhotos.length > 0 && (
              <div className="mark-fix-photos">
                {draftPhotos.map((photo, index) => (
                  <Thumb
                    key={index}
                    photo={{ name: photo.file.name, file: photo.file }}
                    previewUrl={photo.url}
                    onRemove={
                      sending
                        ? null
                        : () => {
                            releasePhotos([photo]);
                            setDraftPhotos((items) => items.filter((item) => item !== photo));
                          }
                    }
                  />
                ))}
              </div>
            )}
            {photosFull && (
              <p className="mark-fix-limit">Up to {MOST_NOTE_PHOTOS} pictures per fix.</p>
            )}
            <div className="mark-fix-note-tools">
              <div className="mark-fix-box-buttons">
                <button
                  type="button"
                  className="tap-area"
                  aria-label="Draw a box"
                  title="Draw a box"
                  aria-pressed={drawingBoxes}
                  disabled={sending}
                  onClick={() => setDrawingBoxes((active) => !active)}
                >
                  <span aria-hidden="true">□</span>
                </button>
                <button
                  type="button"
                  className="tap-area"
                  aria-label="Undo the last box"
                  title="Undo the last box"
                  disabled={sending || boxes.length === 0}
                  onClick={() => setBoxes((draft) => draft.slice(0, -1))}
                >
                  <span aria-hidden="true">↶</span>
                </button>
              </div>
              <input
                ref={picker}
                type="file"
                accept={PHOTO_TYPES.join(",")}
                multiple
                hidden
                aria-label="Pictures for this fix"
                onChange={(event) => {
                  addPhotos(Array.from(event.target.files ?? []));
                  event.target.value = "";
                }}
              />
              <button
                type="button"
                className="mark-fix-photo tap-area"
                aria-label="Add a picture"
                title="Add a picture"
                disabled={sending || atLimit || photosFull}
                onClick={() => picker.current?.click()}
              >
                <ImageIcon size={16} />
              </button>
              <button type="button" className="mark-fix-add" disabled={!canAdd} onClick={addFix}>
                Add fix
                {!isTouchScreen() && <kbd aria-hidden="true">Enter</kbd>}
              </button>
            </div>
            {atLimit && <p className="mark-fix-limit">10 fixes is the most for one send.</p>}
            {boxes.length >= MAX_MARK_FIX_BOXES && (
              <p className="mark-fix-limit" role="status">
                Three boxes is the most for one fix.
              </p>
            )}
          </div>
        </section>
      </div>
      {confirming && (
        <div className="mark-fix-leave-backdrop">
          <div
            ref={leave}
            className="mark-fix-leave"
            role="alertdialog"
            aria-labelledby={leaveId}
            aria-modal="true"
          >
            <h3 id={leaveId}>Leave without sending?</h3>
            <p>Your unsent fixes will be lost.</p>
            <div className="mark-fix-leave-actions">
              <button type="button" className="tap-area" onClick={onClose}>
                Leave
              </button>
              <button
                type="button"
                className="tap-area"
                ref={keepMarking}
                onClick={() => setConfirming(false)}
              >
                Keep marking
              </button>
            </div>
          </div>
        </div>
      )}
    </dialog>,
    document.body,
  );
}

function thumbnailPicture(preview: HTMLCanvasElement | null) {
  if (!preview) return undefined;
  const { left, top, width, height } = pictureArea(
    { left: 0, top: 0, width: 9, height: 16 },
    preview,
  );
  return {
    left: `${(left / 9) * 100}%`,
    top: `${(top / 16) * 100}%`,
    width: `${(width / 9) * 100}%`,
    height: `${(height / 16) * 100}%`,
  };
}

function snapshot(video: HTMLVideoElement): HTMLCanvasElement | null {
  if (!video.videoWidth || !video.videoHeight || video.readyState < video.HAVE_CURRENT_DATA)
    return null;
  const image = document.createElement("canvas");
  image.width = 60;
  image.height = Math.max(1, Math.round((60 * video.videoHeight) / video.videoWidth));
  const context = image.getContext("2d");
  if (!context) return null;
  // Retain the actual canvas without reading its pixels, including for videos from another site.
  context.drawImage(video, 0, 0, image.width, image.height);
  return image;
}

function MarkFixTrack({
  times,
  at,
  duration,
  marked,
  onSeek,
}: {
  times: readonly SceneTime[];
  at: number;
  duration: number;
  marked: readonly MarkedFix[];
  onSeek: (at: number) => void;
}) {
  const dragging = useRef<number | null>(null);
  const parts = timelineParts(times, duration);
  const left = (time: number) => `${duration > 0 ? (time / duration) * 100 : 0}%`;

  function seekAtPointer(event: PointerEvent<HTMLDivElement>) {
    const bounds = event.currentTarget.getBoundingClientRect();
    if (bounds.width > 0) onSeek(((event.clientX - bounds.left) / bounds.width) * duration);
  }

  return (
    <div
      className="mark-fix-track tap-area"
      role="slider"
      tabIndex={0}
      aria-label="Scenes and time"
      aria-valuemin={0}
      aria-valuemax={duration}
      aria-valuenow={Math.min(at, duration)}
      aria-valuetext={clock(at)}
      onPointerDown={(event) => {
        if (event.button !== 0 || dragging.current !== null) return;
        dragging.current = event.pointerId;
        event.currentTarget.setPointerCapture?.(event.pointerId);
        seekAtPointer(event);
      }}
      onPointerMove={(event) => {
        if (dragging.current === event.pointerId) seekAtPointer(event);
      }}
      onPointerUp={() => {
        dragging.current = null;
      }}
      onLostPointerCapture={() => {
        dragging.current = null;
      }}
      onPointerCancel={() => {
        dragging.current = null;
      }}
      onKeyDown={(event) => {
        switch (event.key) {
          case "ArrowLeft":
          case "ArrowDown":
            onSeek(stepTime(at, -1, duration));
            break;
          case "ArrowRight":
          case "ArrowUp":
            onSeek(stepTime(at, 1, duration));
            break;
          case "Home":
            onSeek(0);
            break;
          case "End":
            onSeek(duration);
            break;
          default:
            return;
        }
        event.preventDefault();
      }}
    >
      {parts.length ? (
        parts.map((part) => (
          <span
            key={part.start}
            className="mark-fix-part"
            data-active={part.scene !== null && at >= part.start && at < part.end}
            style={{ flexGrow: part.end - part.start }}
            aria-hidden="true"
          >
            {part.scene}
          </span>
        ))
      ) : (
        <span className="mark-fix-part" aria-hidden="true" />
      )}
      <span className="mark-fix-playhead" aria-hidden="true" style={{ left: left(at) }} />
      {marked.map((fix) => (
        <span
          key={fix.id}
          className="mark-fix-dot"
          aria-hidden="true"
          style={{ left: left(fix.at) }}
        />
      ))}
    </div>
  );
}
