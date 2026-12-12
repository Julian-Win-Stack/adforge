import { afterEach, beforeEach, expect, test, vi } from "vitest";

// The real length reader (the test setup stands in a fake for every other test file).
const { videoSeconds } = await vi.importActual<typeof import("./videoLength")>("./videoLength");

/** The video element the reader makes, with what the browser would say of the file. */
let made: HTMLVideoElement & { duration: number };
const makeElement = document.createElement.bind(document);

beforeEach(() => {
  vi.useFakeTimers();
  URL.createObjectURL = vi.fn(() => "blob:clip");
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(document, "createElement").mockImplementation((tag: string) => {
    const element = makeElement(tag);
    if (tag === "video") made = element as typeof made;
    return element;
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const clip = () => new File(["clip"], "clip.mov", { type: "video/quicktime" });

/** Reads `clip` while the browser answers with `answer` on the element. */
function read(answer: (video: typeof made) => void) {
  const seconds = videoSeconds(clip());
  answer(made);
  return seconds;
}

test("reads the length the file's header gives, and lets the file go", async () => {
  const seconds = read((video) => {
    Object.defineProperty(video, "duration", { value: 99.4 });
    video.dispatchEvent(new Event("loadedmetadata"));
  });

  expect(await seconds).toBe(99.4);
  expect(made.preload).toBe("metadata");
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:clip");
});

test("a length the browser can't give (endless, or none) is unread", async () => {
  const endless = read((video) => {
    Object.defineProperty(video, "duration", { value: Infinity });
    video.dispatchEvent(new Event("loadedmetadata"));
  });
  expect(await endless).toBeNull();

  const broken = read((video) => video.dispatchEvent(new Event("error")));
  expect(await broken).toBeNull();
});

test("a browser that never answers gives up after 5 seconds", async () => {
  const seconds = videoSeconds(clip());
  await vi.advanceTimersByTimeAsync(5000);

  expect(await seconds).toBeNull();
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:clip");
});
