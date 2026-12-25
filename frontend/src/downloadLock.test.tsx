import { createRef, type ReactNode } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { Attachment, CardVersion } from "./api";
import { AttachmentView } from "./ChatAttachment";
import { TriesView } from "./ChatNotices";
import { DownloadLock } from "./downloadLock";
import { DownloadVideo } from "./DownloadVideo";
import { AdReady } from "./FinishedAd";
import { SceneClipPlayer } from "./SceneClipPlayer";
import { VersionThumb } from "./ScenePanel";

// The download lock's smaller cases (spec #2083); its main flow is in App.downloadLock.test.tsx.

const CLIP: Attachment = { position: 1, kind: "video", url: "/media/s2.mp4", scene: 2 };

const VERSION: CardVersion = {
  number: 1,
  label: "v1",
  verdict: "pass",
  problem: "",
  picture: null,
  url: "/media/s2.mp4",
  in_ad: true,
  free: true,
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  delete (navigator as { canShare?: unknown }).canShare;
});

function locked(children: ReactNode, openOffer = () => {}) {
  return render(<DownloadLock.Provider value={openOffer}>{children}</DownloadLock.Provider>);
}

test.each<[string, ReactNode, string]>([
  [
    "a scene's clip",
    <SceneClipPlayer
      url="/media/s2.mp4"
      poster={null}
      captions={[]}
      scene={2}
      label="Scene 2"
      autoPlay={false}
      video={createRef()}
    />,
    "nofullscreen nodownload",
  ],
  [
    "a try listed in a notice",
    <TriesView
      text="Every try failed."
      tries={{
        scene: 2,
        in_ad: null,
        clips: [{ clip: 7, name: "Try 1", version: "v1", url: "/media/t1.mp4", problem: "" }],
      }}
      onMarkFix={() => {}}
    />,
    "nodownload",
  ],
  [
    "a finished ad's card",
    <AdReady
      attachment={{ ...CLIP, scene: null }}
      label="Ad 1"
      title={null}
      picture={null}
      earlier={false}
      onOpen={() => {}}
    />,
    "nodownload",
  ],
  [
    "a clip in a scene's strip",
    <VersionThumb version={VERSION} current={null} previewing={false} onPick={() => {}} />,
    "nodownload",
  ],
])("locked, %s has no save menus", (_, player, controls) => {
  const video = locked(player).container.querySelector("video")!;

  expect(video.getAttribute("controlslist")).toBe(controls);
  expect(fireEvent.contextMenu(video)).toBe(false);
});

test("locked, a video the owner sent keeps the browser's save menus", () => {
  const { container } = locked(
    <AttachmentView attachment={CLIP} role="user" label={null} cover={undefined} />,
  );
  const video = container.querySelector("video")!;

  expect(video.getAttribute("controlslist")).toBeNull();
  expect(fireEvent.contextMenu(video)).toBe(true);
});

test("a locked Download fetches nothing ahead on a phone that shares files", () => {
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  Object.defineProperty(navigator, "canShare", { configurable: true, value: () => true });
  const fetched = vi.fn(async () => new Response("video"));
  vi.stubGlobal("fetch", fetched);
  const openOffer = vi.fn();
  const download = <DownloadVideo url="/media/ad-1.mp4" early />;

  const view = locked(download, openOffer);
  fireEvent.click(screen.getByRole("button", { name: "Download" }));
  expect(openOffer).toHaveBeenCalledOnce();
  expect(fetched).not.toHaveBeenCalled();

  // The same control does fetch ahead once open, so the check above can fail.
  view.unmount();
  render(download);
  expect(fetched).toHaveBeenCalledOnce();
});
