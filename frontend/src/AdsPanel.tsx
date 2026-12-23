import {
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
} from "react";
import type { Attachment, SceneTime } from "./api";
import { clock } from "./FinishedAd";
import { CloseIcon } from "./icons";
import type { MarkFixSource } from "./MarkFixPanel";
import { SceneCardView } from "./ScenePanel";
import type { SceneAsk, SceneWork, WatchClip } from "./sceneWork";
import { DownloadVideo } from "./DownloadVideo";
import { FullscreenFrame } from "./FullscreenFrame";
import { ShareBox, ShareButton, useShare } from "./ShareVideo";
import { pictureLook, PlayThroughButton } from "./PlayThroughButton";
import { cancelPreparing, usePlayThrough } from "./usePlayThrough";
import { useSavedVideo } from "./useSavedVideo";
import { enterActs } from "./enterKey";
import type { PostQuestion } from "./postQuestion";
import { PostQuestionBox } from "./PostQuestionBox";
import type { FixPointer } from "./fixPointer";
import { FIX_POINTER_AREA, FixPointerBubble } from "./FixPointerBubble";
import { DevNoteBox, madeOnLine, spotKey, type ChatDevNotes } from "./DevNotes";
import { NoteIcon } from "./icons";

/** A dev-note link opened the chat at one spot (spec #1974): the ad's video of `version`
 * plays from `scene` (as that video numbers it). Each link opened is a new request. */
export type PanelJump = {
  ad: number;
  version: number | null;
  scene: number | null;
  request: number;
};

/** The version a finished video is: the server's number, or its place for an older server. */
export function videoVersion(video: { attachment: Attachment }, index: number): number {
  return video.attachment.ad_version ?? index + 1;
}

/** One ad as the panel shows it: its name, its scenes' work, and its finished videos, oldest
 * first (none while it is still being made). `cut` says whether the newest video's scene times
 * still match the ad's scenes, so a press on a scene can jump to it. */
export type PanelAd = {
  ad: number;
  label: string;
  clipAdLabel?: string;
  work: SceneWork;
  videos: { attachment: Attachment; message: number }[];
  cut: boolean;
};

/** The owner asked from the chat for an ad's earlier versions; each press is a new request. */
export type EarlierAsk = { ad: number; request: number };

/** Below this width the panel covers the chat instead of sitting beside it (styles.css says
 * the same). */
export const NARROW_PANEL = "(max-width: 1099.98px)";

export function isNarrow(): boolean {
  return window.matchMedia?.(NARROW_PANEL).matches ?? false;
}

/** The right side of a chat: this chat's ads (spec #1006). One tab per ad when there are
 * several. A finished ad shows its newest video, Download, its earlier videos, and a bar with
 * a button per scene in play order: a press plays the ad from that scene and opens it, to
 * preview and swap in its versions and write notes, which Add moves to the message box. A
 * scene with a note there is marked on the bar, and its ad's tab with a dot. The owner can
 * open scene cards while the first ad is still being made. On a
 * narrow screen it covers the chat, and a swipe to the right closes it. */
export function AdsPanel({
  id,
  sessionId,
  ads,
  shown,
  onChoose,
  onClose,
  onMarkFix,
  onDownloaded,
  ask,
  earlier,
  postQuestion = null,
  fixPointer = null,
  devNotes = null,
  jump = null,
}: {
  id: string;
  /** The chat the videos are in, for sharing them; null before the chat is made. */
  sessionId: string | null;
  ads: PanelAd[];
  shown: PanelAd;
  onChoose: (ad: number) => void;
  onClose: () => void;
  onMarkFix: (source: MarkFixSource, trigger: HTMLButtonElement) => void;
  /** The owner downloaded a video of this ad, its newest or an earlier one. */
  onDownloaded?: (ad: number) => void;
  ask: SceneAsk | null;
  earlier: EarlierAsk | null;
  /** “Would you post this ad?” under the shown ad's video, for the chat's own shop owner. */
  postQuestion?: PostQuestion | null;
  /** The lit Mark a fix button and its bubble, on a shop owner's first batch of ads. */
  fixPointer?: FixPointer | null;
  /** Staff only: the chat's dev notes (spec #1974). Null for anyone else. */
  devNotes?: ChatDevNotes | null;
  /** Staff only: the spot a dev-note link opened. */
  jump?: PanelJump | null;
}) {
  const [drag, setDrag] = useState<{ pointer: number; x: number; y: number; by: number } | null>(
    null,
  );
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);

  function onTabKey(event: KeyboardEvent, index: number) {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (step === 0) return;
    event.preventDefault();
    const next = (index + step + ads.length) % ads.length;
    onChoose(ads[next].ad);
    tabs.current[next]?.focus();
  }

  return (
    <section
      id={id}
      className={`results-panel${drag ? " dragging" : ""}`}
      aria-label="Your ads"
      data-area="Your ads panel"
      style={drag ? ({ "--results-panel-drag": `${drag.by}px` } as CSSProperties) : undefined}
      onKeyDown={(event) => {
        if (event.key === "Escape" && isNarrow()) onClose();
      }}
      onPointerDown={(event) => {
        const target = event.target as HTMLElement;
        if (!isNarrow() || !event.isPrimary || target.closest("video, textarea, input")) return;
        setDrag({ pointer: event.pointerId, x: event.clientX, y: event.clientY, by: 0 });
      }}
      onPointerMove={(event) => {
        if (!drag || drag.pointer !== event.pointerId) return;
        const by = event.clientX - drag.x;
        // A swipe mostly down is the panel scrolling, not closing.
        if (Math.abs(event.clientY - drag.y) > Math.abs(by) && drag.by === 0) setDrag(null);
        else setDrag({ ...drag, by: Math.max(0, by) });
      }}
      onPointerUp={(event) => {
        if (!drag || drag.pointer !== event.pointerId) return;
        setDrag(null);
        if (event.clientX - drag.x >= 80) onClose();
      }}
      onPointerCancel={() => setDrag(null)}
    >
      <div className="results-panel-head">
        <h2>Your ads</h2>
        <button
          type="button"
          className="icon-button results-panel-close tap-area"
          aria-label="Close your ads"
          title="Close"
          onClick={onClose}
        >
          <CloseIcon size={14} />
        </button>
      </div>
      {ads.length > 1 && (
        <div className="results-panel-tabs" role="tablist" aria-label="Choose an ad">
          {ads.map((one, index) => (
            <button
              key={one.ad}
              ref={(button) => {
                tabs.current[index] = button;
              }}
              type="button"
              className="tap-area"
              role="tab"
              id={`${id}-tab-${one.ad}`}
              aria-selected={one.ad === shown.ad}
              aria-controls={`${id}-shown`}
              tabIndex={one.ad === shown.ad ? 0 : -1}
              onClick={() => onChoose(one.ad)}
              onKeyDown={(event) => onTabKey(event, index)}
            >
              {one.label}
              {(one.work.noted.length > 0 || one.work.wholeAd.added > 0) && (
                <i className="results-panel-tab-noted" aria-label=", has notes" />
              )}
              {devNotes?.hasAny(one.ad) && (
                <i className="dev-note-mark" aria-label=", has dev notes" />
              )}
            </button>
          ))}
        </div>
      )}
      <div
        className="results-panel-body"
        id={`${id}-shown`}
        role={ads.length > 1 ? "tabpanel" : undefined}
        aria-labelledby={ads.length > 1 ? `${id}-tab-${shown.ad}` : undefined}
      >
        <AdView
          key={`${shown.ad}:${shown.work.revision}`}
          sessionId={sessionId}
          entry={shown}
          onMarkFix={onMarkFix}
          onDownloaded={onDownloaded}
          ask={ask?.ad === shown.ad ? ask : null}
          earlier={earlier?.ad === shown.ad ? earlier : null}
          postQuestion={postQuestion}
          fixPointer={fixPointer}
          devNotes={devNotes}
          jump={jump?.ad === shown.ad ? jump : null}
        />
      </div>
    </section>
  );
}

/** A row of an ad's earlier versions: play it, download it, or share it. */
function EarlierVersion({
  sessionId,
  video,
  number,
  devNoted = false,
  playing,
  onPlay,
  onDownloaded,
}: {
  sessionId: string | null;
  video: PanelAd["videos"][number];
  number: number;
  /** Staff only: this version has a dev note. */
  devNoted?: boolean;
  playing: boolean;
  onPlay: () => void;
  onDownloaded?: () => void;
}) {
  const share = useShare({
    sessionId: sessionId ?? "",
    message: video.message,
    position: video.attachment.position,
  });
  return (
    <li aria-current={playing ? "true" : undefined}>
      <span>
        Version {number}
        {devNoted && <i className="dev-note-mark" aria-label=", has dev notes" />}
      </span>
      <button
        type="button"
        className="tap-area"
        aria-label={`Play version ${number}`}
        onClick={onPlay}
      >
        Play
      </button>
      <DownloadVideo
        className="tap-area"
        url={video.attachment.url}
        early={false}
        label={`Download version ${number}`}
        onDownloaded={onDownloaded}
      />
      {sessionId !== null && (
        <>
          <ShareButton share={share} label={`Share version ${number}`} />
          <ShareBox share={share} />
        </>
      )}
    </li>
  );
}

/** One ad's tab: its video and the way to keep it, or the line that it is still being made;
 * the scene bar; and the scene the owner opened. */
function AdView({
  sessionId,
  entry,
  ask,
  earlier,
  onMarkFix,
  onDownloaded,
  postQuestion,
  fixPointer,
  devNotes,
  jump,
}: {
  sessionId: string | null;
  entry: PanelAd;
  onDownloaded?: (ad: number) => void;
  ask: SceneAsk | null;
  earlier: EarlierAsk | null;
  postQuestion: PostQuestion | null;
  fixPointer: FixPointer | null;
  onMarkFix: (source: MarkFixSource, trigger: HTMLButtonElement) => void;
  devNotes: ChatDevNotes | null;
  jump: PanelJump | null;
}) {
  const { work, videos, label } = entry;
  const video = useRef<HTMLVideoElement>(null);
  const [now, setNow] = useState(0);
  const [playing, setPlaying] = useState(false);
  // Which video plays: the newest, or an earlier one the owner chose (its index in `videos`).
  // A dev-note link starts on the version it names.
  const [chosenVideo, setChosenVideo] = useState<number | null>(() => {
    if (jump?.version == null) return null;
    const index = videos.findIndex((one, at) => videoVersion(one, at) === jump.version);
    return index >= 0 && index < videos.length - 1 ? index : null;
  });
  // The jump whose seek is still to do: done once the video can seek.
  const seekFor = useRef<number | null>(jump?.request ?? null);
  // Whether the whole-ad dev note shows: staff's choice, else open when it has words.
  const [wholeChoice, setWholeChoice] = useState<boolean | null>(null);
  const [list, setList] = useState<{ open: boolean; request?: number } | null>(null);
  const listOpen = earlier && list?.request !== earlier.request ? true : (list?.open ?? false);
  const showList = (open: boolean) => setList({ open, request: earlier?.request });

  const newest = videos.at(-1) ?? null;
  const postBox = postQuestion?.box(entry.ad) ?? null;
  const pointing = fixPointer?.shows(entry.ad) ?? false;
  const markFix = useRef<HTMLButtonElement>(null);
  const older = videos.slice(0, -1);
  const showing = chosenVideo !== null && chosenVideo < older.length ? older[chosenVideo] : newest;
  const src = useSavedVideo(video, showing?.attachment.url ?? "", { save: true });
  const look = usePlayThrough(video, src ?? "");
  const picture = pictureLook(look);
  const isNewest = showing === newest;
  // The playing video's version, for its dev notes (null while the ad has none).
  const showingVersion = showing === null ? null : videoVersion(showing, videos.indexOf(showing));
  const madeOn = showing?.attachment.made_on ?? null;
  const newestShare = useShare({
    sessionId: sessionId ?? "",
    message: newest?.message ?? 0,
    position: newest?.attachment.position ?? 0,
  });
  // The scene times of the video playing; the newest one's only while they match the scenes.
  const times = showing && (!isNewest || entry.cut) ? (showing.attachment.scene_times ?? []) : [];
  // One part per scene of the video, numbered as the video's cut numbers it; `scene` is the
  // scene it is now, or null for one a replan retired, which still plays in this video.
  const parts: { number: number; scene: number | null; time: SceneTime | null }[] =
    times.length > 0
      ? times.map((time) => ({ number: time.scene, scene: currentScene(time), time }))
      : work.cards.map((card) => ({ number: card.scene, scene: card.scene, time: null }));

  // The scene the owner opened, unless the app asked about another since.
  const chosen = work.opened;
  const opened = ask && chosen?.request !== ask.request ? ask.scene : (chosen?.scene ?? null);
  // The ask itself, not a copy: the scene scrolls to it and takes focus once per ask.
  const watch = ask && ask.clip !== null && opened === ask.scene ? (ask as WatchClip) : null;
  const noted = new Set(work.noted);
  const card = opened === null ? null : work.cards.find((one) => one.scene === opened);
  const openedTime = parts.find((part) => part.scene === opened)?.time ?? null;
  // The opened scene as the playing video numbers it: where its dev note is kept.
  const openedNumber = parts.find((part) => part.scene === opened)?.number ?? opened;
  const wholeSpot = { ad: entry.ad, version: showingVersion, scene: null };
  const wholeNoted = devNotes?.has(wholeSpot) ?? false;
  const wholeOpen = wholeChoice ?? wholeNoted;

  /** A dev-note link plays its scene from the start once the video can seek. */
  function seekToJump() {
    const player = video.current;
    if (seekFor.current === null || !jump || !player) return;
    seekFor.current = null;
    const time = jump.scene === null ? null : times.find((one) => one.scene === jump.scene);
    player.currentTime = time?.start ?? 0;
  }

  function press(scene: number | null, time: SceneTime | null) {
    if (scene !== null && opened === scene) {
      work.open(null, ask?.request);
      return;
    }
    if (scene !== null) work.open(scene, ask?.request);
    const player = video.current;
    if (!time || !player) return;
    player.currentTime = time.start;
    // A browser that won't play without a tap first still shows the scene's first frame.
    void player.play()?.catch(() => undefined);
  }

  function play(index: number | null) {
    setChosenVideo(index);
    setNow(0);
  }

  return (
    <div className="results-panel-item">
      {showing && newest ? (
        <>
          <FullscreenFrame
            video={video}
            name={`Watch ${label}'s video full screen`}
            className="results-panel-video-frame play-through-frame"
          >
            <video
              ref={video}
              key={showing.attachment.url}
              className={`results-panel-video ${picture.className}`}
              style={picture.style}
              controls={look.controls}
              playsInline
              preload="auto"
              src={src}
              data-video={showing.attachment.url}
              autoPlay={!isNewest}
              aria-label={isNewest ? `${label}'s video` : `${label}'s earlier version`}
              onPlay={() => setPlaying(true)}
              onPause={() => setPlaying(false)}
              onEnded={() => setPlaying(false)}
              onTimeUpdate={(event) => setNow(event.currentTarget.currentTime)}
              onLoadedMetadata={seekToJump}
            />
            <PlayThroughButton look={look} />
          </FullscreenFrame>
          {!isNewest && (
            <p className="results-panel-earlier-on" role="status">
              <span>Playing an earlier version.</span>
              <button type="button" className="tap-area" onClick={() => play(null)}>
                Back to the newest
              </button>
            </p>
          )}
          <div className="results-panel-actions">
            <DownloadVideo
              key={newest.attachment.url}
              className="results-panel-download tap-area"
              url={newest.attachment.url}
              early
              onDownloaded={() => onDownloaded?.(entry.ad)}
            />
            {sessionId !== null && <ShareButton share={newestShare} />}
            <button
              ref={markFix}
              type="button"
              className={`results-panel-mark-fix tap-area${pointing ? " fix-pointer-lit" : ""}`}
              data-area={pointing ? FIX_POINTER_AREA : undefined}
              onClick={(event) => {
                if (pointing) fixPointer?.end(entry.ad, "marked_fix");
                const player = video.current;
                cancelPreparing(player);
                player?.pause();
                onMarkFix(
                  {
                    label,
                    url: showing.attachment.url,
                    video: { message: showing.message, position: showing.attachment.position },
                    sceneTimes: showing.attachment.scene_times ?? [],
                    initialTime: player?.currentTime ?? 0,
                  },
                  event.currentTarget,
                );
              }}
            >
              Mark a fix
            </button>
            {older.length > 0 && (
              <button
                type="button"
                className="results-panel-earlier-button tap-area"
                aria-expanded={listOpen}
                onClick={() => showList(!listOpen)}
              >
                Earlier versions
              </button>
            )}
          </div>
          {pointing && (
            <FixPointerBubble
              button={markFix}
              onClose={() => fixPointer?.end(entry.ad, "closed")}
            />
          )}
          {sessionId !== null && <ShareBox share={newestShare} />}
          {postQuestion && postBox && <PostQuestionBox box={postBox} question={postQuestion} />}
          {listOpen && older.length > 0 && (
            <ol className="results-panel-earlier" aria-label="Earlier versions">
              {older
                .map((one, index) => ({ one, index }))
                .reverse()
                .map(({ one, index }) => (
                  <EarlierVersion
                    key={one.attachment.url}
                    sessionId={sessionId}
                    video={one}
                    number={videoVersion(one, index)}
                    devNoted={
                      devNotes !== null &&
                      [...parts.map((part) => part.number), null].some((scene) =>
                        devNotes.has({ ad: entry.ad, version: videoVersion(one, index), scene }),
                      )
                    }
                    playing={showing === one}
                    onDownloaded={() => onDownloaded?.(entry.ad)}
                    onPlay={() => play(index)}
                  />
                ))}
            </ol>
          )}
        </>
      ) : (
        <p className="results-panel-making">This ad is still being made.</p>
      )}
      {devNotes && (
        <div className="dev-strip">
          <div className="dev-strip-row">
            <span className="dev-strip-name">
              {label}
              {showingVersion !== null && ` · Version ${showingVersion}`}
            </span>
            <button
              type="button"
              className={`icon-button tap-area dev-strip-note${wholeNoted ? " noted" : ""}`}
              aria-label="Dev note on the whole ad"
              title="Dev note on the whole ad (only admins see this)"
              aria-expanded={wholeOpen}
              onClick={() => setWholeChoice(!wholeOpen)}
            >
              <NoteIcon size={15} />
            </button>
          </div>
          {madeOn && <p className="dev-strip-made">{madeOnLine(madeOn)}</p>}
          {wholeOpen && (
            <DevNoteBox
              key={spotKey(wholeSpot)}
              spot={wholeSpot}
              notes={devNotes}
              label="Dev note on the whole ad"
            />
          )}
        </div>
      )}
      <WholeAdBox work={work} />
      {parts.length > 0 && (
        <div className="scene-bar" role="group" aria-label={`${label}'s scenes`}>
          {parts.map(({ number, scene, time }) => {
            const playsNow = playing && time !== null && now >= time.start && now < time.end;
            const isNoted = scene !== null && noted.has(scene);
            const devNoted =
              devNotes?.has({ ad: entry.ad, version: showingVersion, scene: number }) ?? false;
            return (
              <button
                key={number}
                type="button"
                className={`scene-bar-part tap-area${playsNow ? " playing" : ""}${isNoted ? " noted" : ""}${devNoted ? " dev-noted" : ""}`}
                style={time ? { flexGrow: time.end - time.start } : undefined}
                aria-pressed={scene !== null && opened === scene}
                aria-label={
                  time
                    ? `Scene ${number}, ${clock(time.start)} to ${clock(time.end)}`
                    : `Scene ${number}`
                }
                title={`Scene ${number}`}
                onClick={() => press(scene, time)}
              >
                {number}
              </button>
            );
          })}
        </div>
      )}
      {card ? (
        <div
          className="panel-scene"
          data-area="Scene panel"
          key={`${work.ad}:${work.revision}:${card.scene}`}
        >
          {showing && <SceneHead work={work} scene={card.scene} time={openedTime} noted={noted} />}
          <SceneCardView
            card={card}
            watch={watch?.scene === card.scene ? watch : null}
            work={work}
            layout={showing ? "row" : "card"}
            adLabel={entry.clipAdLabel}
            onMarkFix={onMarkFix}
          />
          {devNotes && openedNumber !== null && (
            <DevNoteBox
              key={spotKey({ ad: entry.ad, version: showingVersion, scene: openedNumber })}
              spot={{ ad: entry.ad, version: showingVersion, scene: openedNumber }}
              notes={devNotes}
              label={`Dev note on scene ${openedNumber}`}
            />
          )}
        </div>
      ) : (
        parts.length > 0 && (
          <p className="results-panel-hint">Tap a scene to change only that scene.</p>
        )
      )}
    </div>
  );
}

/** The ad's Whole ad box: a note about all of the ad, not one scene. Add, or Enter, moves it
 * to the message box and empties the box for the next one; the line under it counts this ad's
 * whole-ad notes waiting there. Words only: photos still go in the chat box. */
function WholeAdBox({ work }: { work: SceneWork }) {
  const { draft, setDraft, add, added } = work.wholeAd;
  const box = useRef<HTMLTextAreaElement>(null);
  const labelId = useId();
  useLayoutEffect(() => {
    const element = box.current;
    if (element === null) return;
    // Measured at its smallest, so deleting lines shrinks it again.
    element.style.setProperty("--note-height", "0px");
    const borders = element.offsetHeight - element.clientHeight;
    element.style.setProperty("--note-height", `${element.scrollHeight + borders}px`);
  }, [draft]);
  const canAdd = draft.trim().length > 0;
  function addNote() {
    if (!canAdd) return;
    add();
    // Straight on to the next note.
    box.current?.focus();
  }
  return (
    <div className="overall-note" role="group" aria-labelledby={labelId}>
      <span className="overall-note-label" id={labelId}>
        Whole ad
      </span>
      <div className="scene-note-box">
        <textarea
          ref={box}
          className="scene-note"
          aria-labelledby={labelId}
          placeholder="What should change in the whole ad?"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (enterActs(event)) {
              event.preventDefault();
              addNote();
            }
          }}
          rows={2}
        />
        <button
          type="button"
          className="scene-note-add tap-area"
          aria-label="Add a note on the whole ad"
          disabled={!canAdd}
          onClick={addNote}
        >
          Add
        </button>
      </div>
      <p className="overall-note-added" role="status">
        {added > 0 && `${added} ${added === 1 ? "note" : "notes"} added to your message`}
      </p>
    </div>
  );
}

/** The opened scene's head: a small picture, its name and times, what it says or shows, and
 * whether it is being fixed or has a note. */
function SceneHead({
  work,
  scene,
  time,
  noted,
}: {
  work: SceneWork;
  scene: number;
  time: SceneTime | null;
  noted: ReadonlySet<number>;
}) {
  const card = work.cards.find((one) => one.scene === scene);
  const inAd = work.versions.get(scene)?.find((one) => one.in_ad);
  const says = inAd?.line ? `“${inAd.line}”` : (inAd?.shows ?? "");
  const picture = inAd?.picture ?? card?.picture?.url ?? null;
  return (
    <div className="panel-scene-row">
      {picture ? <img src={picture} alt="" loading="lazy" /> : <i />}
      <span className="panel-scene-name">
        Scene {scene}{" "}
        {time && (
          <small>
            {clock(time.start)}–{clock(time.end)}
          </small>
        )}
      </span>{" "}
      <span className="panel-scene-says">{says}</span>{" "}
      {card?.busy ? (
        <span className="panel-scene-mark busy">Being fixed</span>
      ) : noted.has(scene) ? (
        <span className="panel-scene-mark">Note</span>
      ) : null}
    </div>
  );
}

function currentScene(time: SceneTime): number | null {
  return time.current_scene === undefined ? time.scene : time.current_scene;
}
