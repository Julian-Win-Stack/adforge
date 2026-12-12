/** How long a time the browser waits to read a video's length before it gives up. */
const READ_WAIT_MS = 5000;

/** The length in seconds of a video the owner added, read from the file's own header before
 * any upload, or null when this browser can't read it (an odd format, or no answer in time):
 * the server then decides. */
export function videoSeconds(file: File): Promise<number | null> {
  return new Promise((resolve) => {
    let url: string;
    try {
      url = URL.createObjectURL(file);
    } catch {
      resolve(null);
      return;
    }
    const video = document.createElement("video");
    const done = (seconds: number | null) => {
      clearTimeout(wait);
      video.removeAttribute("src");
      video.load();
      URL.revokeObjectURL(url);
      resolve(seconds);
    };
    const wait = setTimeout(() => done(null), READ_WAIT_MS);
    video.preload = "metadata";
    video.muted = true;
    video.onloadedmetadata = () =>
      done(Number.isFinite(video.duration) && video.duration > 0 ? video.duration : null);
    video.onerror = () => done(null);
    video.src = url;
  });
}
