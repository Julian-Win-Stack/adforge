import {
  useEffect,
  useId,
  useRef,
  useState,
  type DragEvent,
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { ApiError, LimitReachedError, isVideoFile, type SendAs } from "./api";
import { stopped } from "./FreeAdsStop";
import { useUnsentWork } from "./newVersion";
import { noteWhere, notesMessage } from "./scenes";
import { noteFiles, type NoteList, type SceneNote } from "./sceneWork";
import { asPassage, MAX_PASSAGES, replyWords, ReplyToSelection, useReplies } from "./Passages";
import {
  ATTACHMENT_TYPES,
  AttachmentPreview,
  dragsFiles,
  droppedAttachments,
  pastedAttachments,
} from "./photos";
import { videoSeconds } from "./videoLength";
import { lengthWords, videoLimits, videoRefusal } from "./videoLimits";
import { ArrowUpIcon, ChatIcon, CloseIcon, PlusIcon, ReturnIcon, SquareIcon } from "./icons";
import { enterActs } from "./enterKey";

/** The keys that send with Send now while the agent works, as this computer names them. */
const SEND_NOW_KEYS =
  typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform)
    ? "⌘+Enter"
    : "Ctrl+Enter";

/** The one box the whole app is driven from: free text, photos when there are any, replies to
 * the agent's words and the scene notes added in the ads panel, all sent together.
 * It stays open while the agent works, so the user is never locked out of answering. Its one
 * round button sends, or, while the agent works and the box is empty, pauses; a message sent
 * while the agent works waits for it, so the button shows a return arrow then. */
export function Composer({
  thread,
  text,
  onChange,
  onSend,
  onPause,
  working,
  placeholder,
  notes,
}: {
  thread: RefObject<HTMLDivElement | null>;
  text: string;
  onChange: (text: string) => void;
  onSend: (text: string, photos: File[], as?: SendAs) => Promise<void>;
  /** Offered while there is work to pause; the button stays until the pause notice lands. */
  onPause?: () => Promise<void>;
  /** Whether the agent is working, as the chat's status line says. */
  working: boolean;
  placeholder: string;
  /** The chat's scene notes, which go with whatever is sent next. */
  notes?: NoteList;
}) {
  // A video's length is kept as the browser read it (null: unread).
  const [photos, setPhotos] = useState<{ id: number; file: File; seconds: number | null }[]>([]);
  // How much of a message with a video has gone up, while it goes.
  const [upload, setUpload] = useState<{ files: File[]; sent: number; total: number } | null>(null);
  const lastPhoto = useRef(0);
  const replies = useReplies();
  const [repliesOpen, setRepliesOpen] = useState(false);
  const [sending, setSending] = useState(false);
  const [pausing, setPausing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Why videos just added were left out; its own line, so adding never hides a send's error.
  const [refused, setRefused] = useState<string | null>(null);
  // Added videos whose length is still being read: the box can't send until they are in.
  const [reading, setReading] = useState(0);
  const [dragging, setDragging] = useState(false);
  // A drag enters and leaves each part of the box; it is over the box until it has left all.
  const dragDepth = useRef(0);
  const photoInput = useRef<HTMLInputElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);

  // The box grows with what's typed, up to a few lines, then scrolls.
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [text]);

  const sceneNotes = notes?.notes ?? [];
  const hasSomething =
    text.trim().length > 0 ||
    photos.length > 0 ||
    replies.replies.length > 0 ||
    sceneNotes.length > 0;
  useUnsentWork(hasSomething);
  // A reply without a note needs other words or a file beside it.
  const canSend =
    !sending &&
    reading === 0 &&
    (text.trim().length > 0 ||
      photos.length > 0 ||
      sceneNotes.length > 0 ||
      replies.replies.some(({ note }) => note.trim().length > 0));
  const look: "send" | "pause" | "queue" = hasSomething
    ? working
      ? "queue"
      : "send"
    : onPause
      ? "pause"
      : "send";
  const busy = sending || pausing;

  /** Sends what is in the box; `sendNow` makes the agent read it at once (Send now). */
  async function submit(event?: FormEvent, sendNow = false) {
    event?.preventDefault();
    if (!canSend) return;
    const passages = replies.replies.map(asPassage);
    const pickedFiles = photos.map(({ file }) => file);
    const now = sendNow ? { sendNow: true } : {};
    let message: Parameters<typeof onSend> = [text, pickedFiles, { passages, ...now }];
    const withNotes = notes !== undefined && sceneNotes.length > 0;
    if (notes && withNotes) {
      const { files, ...as } = noteFiles(sceneNotes, notes.multiAd);
      // The server ties either every file of a message to a scene or none.
      if (files.length > 0 && photos.length > 0) {
        setError("Send your own photos in a message of their own, or add them to a scene's note.");
        return;
      }
      message = [
        notesMessage(sceneNotes, text, notes.multiAd),
        files.length > 0 ? files : pickedFiles,
        { passages, ...as, ...now },
      ];
    }
    const sentFiles = message[1];
    if (sentFiles.some(isVideoFile)) {
      message[2] = {
        ...message[2],
        onUpload: (sent, total) => setUpload({ files: sentFiles, sent, total }),
      };
    }
    setSending(true);
    setError(null);
    try {
      await onSend(...message);
      if (withNotes) notes?.clear(sceneNotes.map((note) => note.id));
      onChange("");
      replies.clear();
      setRepliesOpen(false);
      // Only what went: a file added while it was sending stays.
      const went = new Set(pickedFiles);
      setPhotos((have) => have.filter(({ file }) => !went.has(file)));
      setRefused(null);
      if (photoInput.current) photoInput.current.value = "";
    } catch (e) {
      // A refusal at the free ad limit or the money stop shows the stop box instead.
      if (e instanceof LimitReachedError && stopped(e.limit)) return;
      setError(e instanceof ApiError ? e.message : "Couldn't reach the server. Try again.");
    } finally {
      setSending(false);
      setUpload(null);
    }
  }

  async function pause() {
    if (!onPause || pausing) return;
    setPausing(true);
    setError(null);
    try {
      await onPause();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't reach the server. Try again.");
    } finally {
      setPausing(false);
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (enterActs(event)) {
      event.preventDefault();
      // Cmd+Enter (Mac) or Ctrl+Enter while the agent works: Send now. Plain Enter queues.
      void submit(undefined, working && (event.metaKey || event.ctrlKey));
    }
  }

  /** Adds what the owner picked, dropped or pasted. A video too long for the app to watch,
   * or past the safety stop, is left out at once, before any upload, and the box says why
   * beside `alsoSaid`. Its length is read from the file first; photos alone go in at once. */
  function addFiles(picked: Iterable<File> | null, alsoSaid: string | null = null) {
    if (sending) return;
    const files = Array.from(picked ?? []);
    const read = (file: File) =>
      isVideoFile(file) && file.size <= videoLimits().mostBytes
        ? videoSeconds(file)
        : Promise.resolve(null);
    if (!files.some(isVideoFile)) {
      keep(
        files.map((file) => ({ file, seconds: null })),
        alsoSaid,
      );
      return;
    }
    setReading((count) => count + 1);
    void Promise.all(files.map(async (file) => ({ file, seconds: await read(file) })))
      .then((measured) => keep(measured, alsoSaid))
      .finally(() => setReading((count) => count - 1));
  }

  /** Puts in the box the files whose lengths are known, leaving out the refused ones. */
  function keep(measured: { file: File; seconds: number | null }[], alsoSaid: string | null) {
    const refusals = measured.map(({ file, seconds }) =>
      isVideoFile(file) ? videoRefusal(file, seconds) : null,
    );
    const kept = measured
      .filter((_, index) => refusals[index] === null)
      .map((added) => ({ id: ++lastPhoto.current, ...added }));
    if (kept.length > 0) setPhotos((have) => [...have, ...kept]);
    const said = [alsoSaid, ...refusals].filter((line) => line !== null);
    setRefused(said.length > 0 ? said.join(" ") : null);
    if (photoInput.current) photoInput.current.value = "";
  }

  /** Photos and videos dropped anywhere on the box are added as if picked. */
  /** Text or a link dragged in is left to the box, which writes it in. */
  function onDrop(event: DragEvent<HTMLFormElement>) {
    dragDepth.current = 0;
    setDragging(false);
    if (!dragsFiles(event)) return;
    event.preventDefault();
    if (sending) return;
    const { usable, leftOut } = droppedAttachments(event.dataTransfer.files);
    addFiles(usable, leftOut);
  }

  function dropPhoto(id: number) {
    setPhotos((have) => have.filter((photo) => photo.id !== id));
    if (photoInput.current) photoInput.current.value = "";
  }

  return (
    <form
      className={`composer${dragging ? " drop-target" : ""}`}
      aria-label="Message box"
      data-area="Message box"
      onSubmit={submit}
      onDragEnter={(event) => {
        if (!dragsFiles(event)) return;
        dragDepth.current += 1;
        setDragging(true);
      }}
      // Without this the browser opens a dropped file in place of the app.
      onDragOver={(event) => {
        if (dragsFiles(event)) event.preventDefault();
      }}
      onDragLeave={(event) => {
        if (!dragsFiles(event)) return;
        dragDepth.current = Math.max(0, dragDepth.current - 1);
        if (dragDepth.current === 0) setDragging(false);
      }}
      onDrop={onDrop}
    >
      <ReplyToSelection
        thread={thread}
        canPick={!sending && replies.replies.length < MAX_PASSAGES}
      />
      <ComposerChips
        chips={[
          {
            key: "replies",
            icon: <ChatIcon />,
            label: `${replies.replies.length} ${replies.replies.length === 1 ? "reply" : "replies"}`,
            open: repliesOpen,
            onToggle: () => setRepliesOpen((was) => !was),
            rows: replies.replies.map((reply, index) => (
              <ChipRow
                key={reply.id}
                mark={String(index + 1)}
                quote={replyWords(reply)}
                note={reply.note}
                removeLabel={`Remove reply ${index + 1}`}
                disabled={sending}
                onRemove={() => replies.remove(reply.id)}
              />
            )),
          },
          ...(notes
            ? [
                {
                  key: "scene notes",
                  icon: <ChatIcon />,
                  label: notesLabel(sceneNotes),
                  open: notes.open,
                  onToggle: () => notes.setOpen(!notes.open),
                  rows: sceneNotes.map((note) => (
                    <SceneNoteRow
                      key={note.id}
                      note={note}
                      where={noteWhere(note, notes.multiAd)}
                      disabled={sending}
                      onChange={(words) => notes.change(note.id, words)}
                      onRemove={() => notes.remove(note.id)}
                    />
                  )),
                },
              ]
            : []),
        ]}
      />
      {photos.length > 0 && (
        <div className="composer-previews">
          {photos.map(({ id, file }) => (
            <figure className="composer-preview" key={id} data-said="A picked file">
              <AttachmentPreview file={file} />
              {upload && isVideoFile(file) && (
                <UploadRing percent={uploaded(upload, file).percent} />
              )}
              <button
                type="button"
                className="composer-preview-remove"
                data-said="Remove a picked file"
                aria-label={`Remove ${file.name}`}
                disabled={sending}
                onClick={() => dropPhoto(id)}
              >
                <CloseIcon />
              </button>
            </figure>
          ))}
        </div>
      )}
      {upload && (
        <ul className="composer-uploads" aria-label="Uploads">
          {/* Every video going: the box's own, or a scene note's. */}
          {upload.files.filter(isVideoFile).map((file, index) => {
            const seconds = photos.find((photo) => photo.file === file)?.seconds ?? null;
            return (
              <li key={index}>
                <span className="composer-upload-name" data-said="A file being sent">
                  {file.name}
                  {seconds !== null && (
                    <span className="composer-upload-length"> · {lengthWords(seconds)}</span>
                  )}
                </span>
                <span className="composer-upload-sent">
                  Uploading {uploadedWords(uploaded(upload, file).sent, file.size)}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      <textarea
        ref={box}
        aria-label="Message"
        placeholder={placeholder}
        value={text}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={onKeyDown}
        onPaste={(event) => addFiles(pastedAttachments(event))}
        rows={1}
      />
      {[refused, error].map(
        (line) =>
          line && (
            <p
              key={line}
              role="alert"
              className="notice info inline"
              data-said={
                line === refused ? "A line about a refused file" : "A line about a problem"
              }
            >
              {line}
            </p>
          ),
      )}
      <div className="composer-row">
        <input
          ref={photoInput}
          className="visually-hidden"
          aria-label="Photos"
          type="file"
          multiple
          accept={ATTACHMENT_TYPES.join(",")}
          disabled={sending}
          onChange={(event) => addFiles(event.target.files)}
          tabIndex={-1}
        />
        <button
          type="button"
          className="attach tap-area"
          aria-label="Attach photos"
          title="Attach photos or videos"
          disabled={sending}
          onClick={() => photoInput.current?.click()}
        >
          <PlusIcon />
        </button>
        {look === "pause" ? (
          <button
            type="button"
            className="send tap-area"
            data-look="pause"
            aria-label="Pause"
            title="Stop starting new work until you write"
            onClick={pause}
            disabled={busy}
          >
            {pausing ? <span className="spinner" /> : <SquareIcon />}
          </button>
        ) : (
          <button
            type="submit"
            className="send tap-area"
            data-look={look}
            aria-label={look === "queue" ? "Send, the agent reads it next" : "Send"}
            title={
              look === "queue"
                ? `The agent reads it next. ${SEND_NOW_KEYS} sends it now.`
                : undefined
            }
            disabled={busy || !canSend}
          >
            {sending ? (
              <span className="spinner" />
            ) : look === "queue" ? (
              <ReturnIcon />
            ) : (
              <ArrowUpIcon />
            )}
          </button>
        )}
      </div>
    </form>
  );
}

/** How much of `file` has gone up: the share of the request sent, laid over the files in the
 * order they go, as the request carries them one after another. */
function uploaded(
  upload: { files: File[]; sent: number; total: number },
  file: File,
): { sent: number; percent: number } {
  const all = upload.files.reduce((sum, each) => sum + each.size, 0);
  const sentOfFiles = upload.total > 0 ? (upload.sent / upload.total) * all : 0;
  const before = upload.files
    .slice(0, upload.files.indexOf(file))
    .reduce((sum, each) => sum + each.size, 0);
  const sent = Math.min(file.size, Math.max(0, sentOfFiles - before));
  return { sent, percent: file.size > 0 ? Math.floor((sent / file.size) * 100) : 100 };
}

/** "143 of 340 MB": what has gone up of a file, both in the file's own unit. */
function uploadedWords(sent: number, size: number): string {
  const [unit, per] = size >= 1_000_000_000 ? ["GB", 1_000_000_000] : ["MB", 1_000_000];
  const amount = (bytes: number) => {
    const value = bytes / per;
    return String(value < 10 ? Math.floor(value * 10) / 10 : Math.floor(value));
  };
  return `${amount(sent)} of ${amount(size)} ${unit}`;
}

/** A ring over a video's picture that fills as it uploads, with its percent in the middle. */
function UploadRing({ percent }: { percent: number }) {
  const around = 2 * Math.PI * 20;
  return (
    <span
      className="composer-upload-ring"
      role="progressbar"
      aria-label="Uploaded"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={percent}
    >
      <svg viewBox="0 0 48 48" aria-hidden="true">
        <circle className="composer-upload-ring-track" cx="24" cy="24" r="20" />
        <circle
          className="composer-upload-ring-fill"
          cx="24"
          cy="24"
          r="20"
          strokeDasharray={around}
          strokeDashoffset={around * (1 - percent / 100)}
        />
      </svg>
      <span className="composer-upload-percent">{percent}%</span>
    </span>
  );
}

/** One chip over the message box naming what goes with the message, and the rows of the list
 * a press on it opens and closes. A chip with no rows isn't shown. */
export type ComposerChipProps = {
  key: string;
  icon: ReactNode;
  label: string;
  open: boolean;
  onToggle: () => void;
  rows: ReactNode[];
};

/** The chips over the message box side by side, and under them each open chip's list. */
export function ComposerChips({ chips }: { chips: ComposerChipProps[] }) {
  const id = useId();
  const shown = chips.filter((chip) => chip.rows.length > 0);
  if (shown.length === 0) return null;
  const listId = (key: string) => `${id}-${key.replace(/\W/g, "-")}`;
  return (
    <div className="passage-chip-wrap">
      <div className="composer-chips">
        {shown.map((chip) => (
          <button
            key={chip.key}
            type="button"
            className="passage-chip"
            aria-expanded={chip.open}
            aria-controls={chip.open ? listId(chip.key) : undefined}
            onClick={chip.onToggle}
          >
            {chip.icon}
            {chip.label}
          </button>
        ))}
      </div>
      {shown
        .filter((chip) => chip.open)
        .map((chip) => (
          <div
            key={chip.key}
            id={listId(chip.key)}
            className="passage-list"
            role="list"
            aria-label={chip.label}
          >
            {chip.rows}
          </div>
        ))}
    </div>
  );
}

/** One row of a chip's list: its number, its words on one line, a note under them, and ✕. */
export function ChipRow({
  mark,
  quote,
  note,
  removeLabel,
  disabled,
  onRemove,
}: {
  mark: string;
  quote: string;
  note?: string;
  removeLabel: string;
  disabled?: boolean;
  onRemove: () => void;
}) {
  return (
    <div className="passage-row" role="listitem">
      <span className="passage-row-mark">{mark}</span>
      <q className="passage-row-quote" title={quote}>
        {quote}
      </q>
      <button
        type="button"
        className="passage-row-remove"
        aria-label={removeLabel}
        disabled={disabled}
        onClick={onRemove}
      >
        <CloseIcon size={12} />
      </button>
      {note && (
        <span className="passage-row-note" data-said="A note on a passage">
          {note}
        </span>
      )}
    </div>
  );
}

/** The message box's chip for the listed notes: "2 scene notes", or "3 notes" once any of
 * them is on a whole ad. */
function notesLabel(notes: readonly SceneNote[]): string {
  const kind = notes.some(({ scene }) => scene === null) ? "" : "scene ";
  return `${notes.length} ${kind}${notes.length === 1 ? "note" : "notes"}`;
}

/** A scene note's row: where it is, its words, a mark when it carries files, and ✕. A press on
 * the words turns them into a field: Enter or leaving it saves, empty removes the note, and
 * Escape leaves it as it was. */
function SceneNoteRow({
  note,
  where,
  disabled,
  onChange,
  onRemove,
}: {
  note: SceneNote;
  where: string;
  disabled: boolean;
  onChange: (text: string) => void;
  onRemove: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const done = useRef(false);
  const photos = note.files.filter((file) => !isVideoFile(file)).length;
  const videos = note.files.length - photos;
  const files = [
    photos > 0 && `${photos} ${photos === 1 ? "photo" : "photos"}`,
    videos > 0 && `${videos} ${videos === 1 ? "video" : "videos"}`,
  ]
    .filter(Boolean)
    .join(", ");

  function finish(save: string | null) {
    if (done.current) return;
    done.current = true;
    setEditing(false);
    if (save !== null && save.trim() !== note.text) onChange(save);
  }

  return (
    <div className="passage-row scene-note-row" role="listitem">
      <span className="passage-row-mark scene-note-row-where">{where}</span>
      {editing ? (
        <input
          className="scene-note-row-field"
          aria-label="Change this note"
          defaultValue={note.text}
          autoFocus
          onFocus={(event) => {
            const end = event.currentTarget.value.length;
            event.currentTarget.setSelectionRange(end, end);
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.nativeEvent.isComposing) {
              // Not the message box's form: Enter here saves the note only.
              event.preventDefault();
              finish(event.currentTarget.value);
            } else if (event.key === "Escape") {
              event.preventDefault();
              event.stopPropagation();
              finish(null);
            }
          }}
          onBlur={(event) => finish(event.currentTarget.value)}
        />
      ) : (
        <button
          type="button"
          className="scene-note-row-words"
          data-said="A scene note"
          title="Tap to change"
          disabled={disabled}
          onClick={() => {
            done.current = false;
            setEditing(true);
          }}
        >
          {note.text}
        </button>
      )}
      <button
        type="button"
        className="passage-row-remove"
        aria-label={`Remove the note on ${where.toLowerCase().replace(" · ", ", ")}`}
        disabled={disabled}
        onClick={onRemove}
      >
        <CloseIcon size={12} />
      </button>
      {files && <span className="scene-note-row-files">{files}</span>}
    </div>
  );
}
