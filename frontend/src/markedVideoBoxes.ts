type Size = { width: number; height: number };
type Area = Size & { left: number; top: number };
type Point = { x: number; y: number };

/** The picture's area in client coordinates for a centered, contained video. */
export function pictureArea(player: Area, video: Size): Area {
  if (video.width <= 0 || video.height <= 0) return player;

  const scale = Math.min(player.width / video.width, player.height / video.height);
  const width = video.width * scale;
  const height = video.height * scale;
  return {
    left: player.left + (player.width - width) / 2,
    top: player.top + (player.height - height) / 2,
    width,
    height,
  };
}

export function boxFromDrag(picture: Area, start: Point, end: Point) {
  const { left, top, width, height } = picture;
  if (width <= 0 || height <= 0) return null;

  const firstX = start.x - left;
  const firstY = start.y - top;
  if (firstX < 0 || firstX > width || firstY < 0 || firstY > height) return null;

  const lastX = Math.max(0, Math.min(width, end.x - left));
  const lastY = Math.max(0, Math.min(height, end.y - top));
  // Subtracting fractional CSS positions can put an exact two percent just below the limit.
  const roundingError = 1e-8;
  if (
    Math.abs(lastX - firstX) + roundingError < width / 50 ||
    Math.abs(lastY - firstY) + roundingError < height / 50
  )
    return null;

  const x1 = Math.round((Math.min(firstX, lastX) / width) * 10000);
  const y1 = Math.round((Math.min(firstY, lastY) / height) * 10000);
  const x2 = Math.round((Math.max(firstX, lastX) / width) * 10000);
  const y2 = Math.round((Math.max(firstY, lastY) / height) * 10000);
  return { x: x1 / 10000, y: y1 / 10000, w: (x2 - x1) / 10000, h: (y2 - y1) / 10000 };
}
