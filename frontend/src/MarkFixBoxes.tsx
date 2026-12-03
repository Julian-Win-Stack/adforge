import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type RefObject,
} from "react";
import { boxFromDrag, pictureArea } from "./markedVideoBoxes";

export const MAX_MARK_FIX_BOXES = 3;
export type MarkFixBox = NonNullable<ReturnType<typeof boxFromDrag>>;

const noBoxes: readonly MarkFixBox[] = [];

export function MarkFixBoxMarks({
  boxes,
  faded = false,
  style,
}: {
  boxes: readonly MarkFixBox[];
  faded?: boolean;
  style?: CSSProperties;
}) {
  if (boxes.length === 0) return null;

  return (
    <div className={`mark-fix-box-marks${faded ? " faded" : ""}`} aria-hidden="true" style={style}>
      {boxes.map(({ x, y, w, h }, index) => (
        <span
          className="mark-fix-box"
          key={index}
          style={{
            left: `${x * 100}%`,
            top: `${y * 100}%`,
            width: `${w * 100}%`,
            height: `${h * 100}%`,
          }}
        />
      ))}
    </div>
  );
}

export function MarkFixBoxes({
  player,
  enabled,
  boxes,
  shown = noBoxes,
  onStart,
  onBox,
}: {
  player: RefObject<HTMLVideoElement | null>;
  enabled: boolean;
  boxes: readonly MarkFixBox[];
  shown?: readonly MarkFixBox[];
  onStart: () => void;
  onBox: (box: MarkFixBox) => void;
}) {
  const surface = useRef<HTMLDivElement>(null);
  const drag = useRef<{
    id: number;
    start: { x: number; y: number };
    picture: ReturnType<typeof pictureArea>;
  } | null>(null);
  const [style, setStyle] = useState<CSSProperties>();
  const [preview, setPreview] = useState<MarkFixBox | null>(null);
  const canDraw = enabled && boxes.length < MAX_MARK_FIX_BOXES;

  const resetDrag = useCallback(() => {
    drag.current = null;
    setPreview(null);
  }, []);

  useEffect(() => {
    const video = player.current;
    const overlay = surface.current;
    if (!video || !overlay) return;

    const resize = () => {
      const picture = getPicture(video);
      const frame = overlay.getBoundingClientRect();
      setStyle({ ...picture, left: picture.left - frame.left, top: picture.top - frame.top });
    };

    const first = requestAnimationFrame(resize);
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(resize);
    observer?.observe(video);
    observer?.observe(overlay);
    video.addEventListener("loadedmetadata", resize);
    video.addEventListener("resize", resize);
    video.addEventListener("play", resetDrag);
    video.addEventListener("seeking", resetDrag);
    return () => {
      cancelAnimationFrame(first);
      observer?.disconnect();
      video.removeEventListener("loadedmetadata", resize);
      video.removeEventListener("resize", resize);
      video.removeEventListener("play", resetDrag);
      video.removeEventListener("seeking", resetDrag);
    };
  }, [player, resetDrag]);

  const drawn = preview ? [...boxes, preview] : boxes;
  const faded = drawn.length === 0;
  return (
    <span
      ref={surface}
      role="group"
      aria-label="Mark boxes on this picture"
      className={`mark-fix-box-tool${enabled ? " drawing" : ""}`}
      onPointerDown={(event) => {
        const video = player.current;
        if (!canDraw || !video || !event.isPrimary || event.button !== 0) return;
        if (video.videoWidth <= 0 || video.videoHeight <= 0) return;

        const picture = getPicture(video);
        const x = event.clientX;
        const y = event.clientY;
        if (x < picture.left || x > picture.left + picture.width) return;
        if (y < picture.top || y > picture.top + picture.height) return;

        const frame = event.currentTarget.getBoundingClientRect();
        setStyle({ ...picture, left: picture.left - frame.left, top: picture.top - frame.top });
        drag.current = { id: event.pointerId, start: { x, y }, picture };
        event.currentTarget.setPointerCapture?.(event.pointerId);
        event.preventDefault();
        onStart();
      }}
      onPointerMove={(event) => {
        const pending = drag.current;
        if (!pending || pending.id !== event.pointerId) return;
        setPreview(
          boxFromDrag(pending.picture, pending.start, { x: event.clientX, y: event.clientY }),
        );
      }}
      onPointerUp={(event) => {
        const pending = drag.current;
        if (!pending || pending.id !== event.pointerId) return;
        resetDrag();
        if (!canDraw) return;
        const box = boxFromDrag(pending.picture, pending.start, {
          x: event.clientX,
          y: event.clientY,
        });
        if (box) onBox(box);
      }}
      onPointerCancel={resetDrag}
      onLostPointerCapture={resetDrag}
    >
      <MarkFixBoxMarks boxes={faded ? shown : drawn} faded={faded} style={style} />
    </span>
  );
}

function getPicture(video: HTMLVideoElement) {
  return pictureArea(video.getBoundingClientRect(), {
    width: video.videoWidth,
    height: video.videoHeight,
  });
}
