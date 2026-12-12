/** What the app takes of a chat video: the longest it watches, in seconds (the server's
 * `WATCH_VIDEO_MOST_SECONDS`), and the most bytes, not a rule for the owner but a safety stop
 * for the server's disk. The server sends both with its chats; these are the same numbers,
 * used until it has. */
export type VideoLimits = { mostSeconds: number; mostBytes: number };

let limits: VideoLimits = { mostSeconds: 180, mostBytes: 2_000_000_000 };

/** The limits as the server last said them. */
export function videoLimits(): VideoLimits {
  return limits;
}

/** Keeps the limits a chat came with (`video_limits`); a server that sent none, or numbers
 * that make no sense, changes nothing. */
export function heardVideoLimits(
  sent: { most_seconds?: unknown; most_bytes?: unknown } | undefined,
) {
  const { most_seconds: seconds, most_bytes: bytes } = sent ?? {};
  if (typeof seconds === "number" && seconds > 0 && typeof bytes === "number" && bytes > 0) {
    limits = { mostSeconds: seconds, mostBytes: bytes };
  }
}

/** A length said in plain words: "40 seconds", "7 minutes", "1 min 39 s" when the minutes
 * alone would round it. */
export function lengthWords(seconds: number): string {
  const whole = Math.round(seconds);
  if (whole < 60) return `${whole} ${whole === 1 ? "second" : "seconds"}`;
  const minutes = Math.floor(whole / 60);
  const rest = whole % 60;
  if (rest === 0) return `${minutes} ${minutes === 1 ? "minute" : "minutes"}`;
  return `${minutes} min ${rest} s`;
}

/** Bytes in the units the owner's computer shows them: "340 MB", "2.4 GB", "4.2 MB". */
export function sizeWords(bytes: number): string {
  if (bytes >= 1_000_000_000) return `${trim(bytes / 1_000_000_000)} GB`;
  return `${trim(bytes / 1_000_000)} MB`;
}

function trim(amount: number): string {
  return amount < 10 ? String(Math.round(amount * 10) / 10) : String(Math.round(amount));
}

/** Why a video the owner just added can't be taken, in one line that says what to do, or
 * null when it can. `seconds` is its length as the browser read it (null: unread, and the
 * server decides). */
export function videoRefusal(
  video: File,
  seconds: number | null,
  { mostSeconds, mostBytes }: VideoLimits = videoLimits(),
): string | null {
  if (video.size > mostBytes) {
    return `${video.name} is ${sizeWords(video.size)}. The app takes videos up to ${sizeWords(mostBytes)}. Cut it shorter and add it again.`;
  }
  if (seconds !== null && seconds > mostSeconds) {
    return `${video.name} is ${overLength(seconds, mostSeconds)} long. The app watches videos up to ${lengthWords(mostSeconds)}. Cut it to the part that matters and add it again.`;
  }
  return null;
}

/** A too-long video's length in whole minutes, unless that would read as no longer than
 * the limit ("3 minutes" for 3 min 20 s against 3 minutes): then minutes and seconds. */
function overLength(seconds: number, mostSeconds: number): string {
  const minutes = Math.round(seconds / 60);
  if (minutes * 60 > mostSeconds) return `${minutes} ${minutes === 1 ? "minute" : "minutes"}`;
  // Rounded up, so a video just over the limit never reads as the limit itself.
  return lengthWords(Math.ceil(seconds));
}
