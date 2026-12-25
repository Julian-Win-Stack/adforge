import { StrictMode } from "react";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { AdsPanel, type PanelAd } from "./AdsPanel";
import type { Attachment, CardVersion, Message } from "./api";
import { App } from "./App";
import { AttachmentView } from "./ChatAttachment";
import { TriesView } from "./ChatNotices";
import { AdReady } from "./FinishedAd";
import { useSceneWork } from "./sceneWork";

// Spec #1404: a video may fetch video bytes before play is pressed only if it is the main
// player of the ads panel or of the shared-video page. Every other video in the chat loads
// nothing until played (it shows its picture), or, with no picture to show, loads its first
// frame only once it comes near the screen.

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

/** A stand-in IntersectionObserver that reports what `show` says is on screen. */
function stubObserver() {
  const watchers: {
    callback: IntersectionObserverCallback;
    options?: IntersectionObserverInit;
    elements: Element[];
  }[] = [];
  class Watcher {
    elements: Element[] = [];
    constructor(
      public callback: IntersectionObserverCallback,
      public options?: IntersectionObserverInit,
    ) {
      watchers.push(this);
    }
    observe(element: Element) {
      this.elements.push(element);
    }
    unobserve() {}
    disconnect() {
      this.elements = [];
    }
    takeRecords() {
      return [];
    }
  }
  vi.stubGlobal("IntersectionObserver", Watcher);
  return {
    watches: (element: Element) => watchers.some((one) => one.elements.includes(element)),
    roots: () => watchers.map((watcher) => watcher.options?.root),
    show(element: Element, onScreen: boolean) {
      act(() => {
        for (const watcher of watchers.filter((one) => one.elements.includes(element)))
          watcher.callback(
            [{ target: element, isIntersecting: onScreen } as IntersectionObserverEntry],
            watcher as unknown as IntersectionObserver,
          );
      });
    },
  };
}

const clip: Attachment = {
  position: 1,
  kind: "video",
  url: "/media/s3.mp4",
  scene: 3,
  version: "v1",
};

test("a chat clip with its starting picture loads nothing until played", () => {
  stubObserver();
  render(
    <AttachmentView attachment={clip} role="agent" label="Scene 3 clip" cover="/media/s3.png" />,
  );
  const video = screen.getByLabelText("Video the agent made");
  expect(video.getAttribute("preload")).toBe("none");
  expect(video.getAttribute("poster")).toBe("/media/s3.png");
});

/** Each video that shows its first frame because no picture of it exists. */
const FIRST_FRAME_VIDEOS: [string, () => HTMLElement][] = [
  [
    "a chat clip with no starting picture",
    () => {
      render(
        <AttachmentView attachment={clip} role="agent" label="Scene 3 clip" cover={undefined} />,
      );
      return screen.getByLabelText("Video the agent made");
    },
  ],
  [
    "a try listed in a notice",
    () => {
      render(
        <TriesView
          text="Every try failed."
          tries={{
            scene: 2,
            in_ad: null,
            clips: [{ clip: 7, name: "Try 1", version: "v1", url: "/media/t1.mp4", problem: "" }],
          }}
          onMarkFix={() => {}}
        />,
      );
      return screen.getByLabelText("Scene 2, Try 1");
    },
  ],
  [
    "a finished ad's card with no picture",
    () => {
      const { container } = render(
        <AdReady
          attachment={{ ...clip, scene: null, url: "/media/ad1.mp4" }}
          label="Ad 1"
          title={null}
          picture={null}
          earlier={false}
          onOpen={() => {}}
        />,
      );
      return container.querySelector("video")!;
    },
  ],
];

test.each(FIRST_FRAME_VIDEOS)("%s loads its first frame only near the screen", (_, show) => {
  const observer = stubObserver();
  const video = show();
  expect(video.getAttribute("preload")).toBe("none");
  observer.show(video, true);
  expect(video.getAttribute("preload")).toBe("metadata");
  observer.show(video, false);
  expect(video.getAttribute("preload")).toBe("metadata");
});

test.each(FIRST_FRAME_VIDEOS)(
  "%s loads at once where nothing can tell what is on screen",
  (_, show) => {
    vi.stubGlobal("IntersectionObserver", undefined);
    expect(show().getAttribute("preload")).toBe("metadata");
  },
);

test("a finished ad's card whose picture goes away loads its first frame once near", () => {
  const observer = stubObserver();
  const card = (picture: string | null) => (
    <AdReady
      attachment={{ ...clip, scene: null, url: "/media/ad1.mp4" }}
      label="Ad 1"
      title={null}
      picture={picture}
      earlier={false}
      onOpen={() => {}}
    />
  );
  const { container, rerender } = render(card("/media/ad1.png"));
  rerender(card(null));
  const video = container.querySelector("video")!;
  expect(video.getAttribute("preload")).toBe("none");
  observer.show(video, true);
  expect(video.getAttribute("preload")).toBe("metadata");
});

test("a clip keeps watching the screen when React mounts it twice", () => {
  const observer = stubObserver();
  render(
    <StrictMode>
      <AttachmentView attachment={clip} role="agent" label="Scene 3 clip" cover={undefined} />
    </StrictMode>,
  );
  const video = screen.getByLabelText("Video the agent made");
  observer.show(video, true);
  expect(video.getAttribute("preload")).toBe("metadata");
});

test("a clip in a scrolling box looks ahead inside that box", () => {
  const observer = stubObserver();
  render(
    <div style={{ overflowY: "auto" }} data-testid="thread">
      <AttachmentView attachment={clip} role="agent" label="Scene 3 clip" cover={undefined} />
    </div>,
  );
  expect(observer.roots()).toEqual([screen.getByTestId("thread")]);
});

const SCENES: Message[] = [1, 2].map((seq) => ({
  seq,
  role: "agent",
  level: "",
  text: "",
  created_at: "2026-10-18T10:00:00Z",
  attachments: [
    seq === 1
      ? { position: 1, kind: "picture", url: "/p1.png", scene: 1, version: "" }
      : { position: 1, kind: "video", url: "/c1.mp4", scene: 1, version: "v1" },
  ],
  step: null,
  suggested_note: null,
}));

/** The ads panel on one ad, showing `videos` as its finished videos. */
function Panel({ videos }: { videos: PanelAd["videos"] }) {
  const work = useSceneWork({ sessionId: "one", messages: SCENES, watch: null });
  const first = work.byAd.get(1);
  if (!first) return null;
  const ad: PanelAd = { ad: 1, label: "Your ad", work: first, videos, cut: true };
  return (
    <AdsPanel
      id="results"
      sessionId="one"
      ads={[ad]}
      shown={ad}
      onChoose={() => {}}
      onClose={() => {}}
      onMarkFix={() => {}}
      ask={{ ad: 1, scene: 1, clip: null, request: 1 }}
      earlier={null}
    />
  );
}

test("a scene's clip with no picture loads its first frame only near the screen", async () => {
  const observer = stubObserver();
  const versions: CardVersion[] = [1, 2].map((number) => ({
    number,
    clip: number,
    label: `v${number} first version`,
    picture: null,
    url: `/clip-${number}.mp4`,
    verdict: "pass",
    problem: "",
    in_ad: number === 1,
    free: number !== 1,
  }));
  vi.stubGlobal("fetch", async () => Response.json([{ scene: 1, versions }]));
  render(<Panel videos={[]} />);
  const card = within(screen.getByRole("article", { name: "Scene 1" }));
  const thumb = (await card.findByRole("button", { name: /^v1,/ })).querySelector("video")!;
  // Found as soon as it is on the page, which can be before React starts watching it.
  await act(async () => {});
  expect(thumb.getAttribute("preload")).toBe("none");
  // The clip is drawn a moment before its watch on the screen starts.
  await waitFor(() => expect(observer.watches(thumb)).toBe(true));
  observer.show(thumb, true);
  expect(thumb.getAttribute("preload")).toBe("metadata");
});

test("the ads panel's ad starts loading as soon as it is shown", async () => {
  stubObserver();
  vi.stubGlobal("fetch", async () => Response.json([]));
  const finished: Attachment = { position: 1, kind: "video", url: "/media/ad1.mp4", scene: null };
  render(<Panel videos={[{ attachment: finished, message: 9 }]} />);
  const player = await screen.findByLabelText("Your ad's video");
  expect(player.getAttribute("preload")).toBe("auto");
});

test("a shared link's video starts loading as soon as it is shown", async () => {
  vi.stubGlobal("fetch", async (url: string) =>
    url.split("?")[0] === "/api/shared/code-1/"
      ? Response.json({ video: "/shared/code-1/video.mp4", download: { state: "open" } })
      : new Response(null, { status: 401 }),
  );
  window.history.replaceState(null, "", "/watch/code-1");
  render(<App />);
  const video = await screen.findByLabelText("Shared video");
  expect(video.getAttribute("preload")).toBe("auto");
});
