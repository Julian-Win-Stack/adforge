import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  forgetSavedVideos,
  isSavedVideo,
  keepSavedVideosFor,
  openSavedVideo,
  saveWatchedVideo,
  savedVideosSettled,
} from "./savedVideos";

const MB = 1024 * 1024;

/** A Cache Storage that keeps answers in memory, as the browser's does on disk. */
class FakeCache {
  entries = new Map<string, Response>();
  async match(request: string) {
    return this.entries.get(new URL(request, location.href).href)?.clone();
  }
  async put(request: string, response: Response) {
    this.entries.set(new URL(request, location.href).href, response);
  }
  async delete(request: string | Request) {
    const key = typeof request === "string" ? new URL(request, location.href).href : request.url;
    return this.entries.delete(key);
  }
  async keys() {
    return [...this.entries.keys()].map((url) => new Request(url));
  }
}

class FakeCaches {
  stores = new Map<string, FakeCache>();
  async open(name: string) {
    if (!this.stores.has(name)) this.stores.set(name, new FakeCache());
    return this.stores.get(name)!;
  }
  async delete(name: string) {
    return this.stores.delete(name);
  }
}

let fakeCaches: FakeCaches;
let fetched: string[];
/** The size of the video each address answers with, and its status. */
let served: Record<string, { bytes: number; status?: number }>;

/** A video's answer: a small body that says how big the video is, as the server's does. */
function video(bytes: number) {
  return new Uint8Array(Math.min(bytes, 1024));
}

function savedCount() {
  let total = 0;
  for (const store of fakeCaches.stores.values()) total += store.entries.size;
  return total;
}

beforeEach(() => {
  localStorage.clear();
  fakeCaches = new FakeCaches();
  vi.stubGlobal("caches", fakeCaches);
  fetched = [];
  served = {};
  vi.stubGlobal(
    "fetch",
    vi.fn(async (address: string) => {
      fetched.push(address);
      const one = served[new URL(address, location.href).pathname];
      if (!one) return new Response("", { status: 404 });
      return new Response(video(one.bytes), {
        status: one.status ?? 200,
        headers: { "Content-Type": "video/mp4", "Content-Length": String(one.bytes) },
      });
    }),
  );
  vi.stubGlobal("navigator", {
    ...navigator,
    storage: { estimate: async () => ({ quota: 100 * 1024 * MB, usage: 0 }) },
  });
});

afterEach(async () => {
  await savedVideosSettled();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("savedVideos", () => {
  it("saves a watched video once and opens it from the copy", async () => {
    served["/media/ad.mp4"] = { bytes: 3 * MB };
    expect(isSavedVideo("/media/ad.mp4")).toBe(false);

    saveWatchedVideo("/media/ad.mp4");
    saveWatchedVideo("/media/ad.mp4#t=0.1");
    await savedVideosSettled();
    saveWatchedVideo("/media/ad.mp4");
    await savedVideosSettled();

    expect(fetched).toHaveLength(1);
    expect(isSavedVideo("/media/ad.mp4#t=0.1")).toBe(true);
    const copy = await openSavedVideo("/media/ad.mp4");
    expect(copy?.size).toBe(1024);
  });

  it("saves only videos the app serves, as whole answers", async () => {
    served["/media/partial.mp4"] = { bytes: MB, status: 206 };
    served["/elsewhere/ad.mp4"] = { bytes: MB };
    saveWatchedVideo("/media/partial.mp4");
    saveWatchedVideo("/elsewhere/ad.mp4");
    saveWatchedVideo("blob:http://localhost/x");
    saveWatchedVideo("/media/missing.mp4");
    await savedVideosSettled();

    expect(savedCount()).toBe(0);
    expect(isSavedVideo("/media/partial.mp4")).toBe(false);
    expect(fetched).not.toContain("/elsewhere/ad.mp4");
  });

  it("skips a video over 200 MB", async () => {
    served["/media/footage.mp4"] = { bytes: 201 * MB };
    saveWatchedVideo("/media/footage.mp4");
    await savedVideosSettled();

    expect(isSavedVideo("/media/footage.mp4")).toBe(false);
    expect(savedCount()).toBe(0);
  });

  it("drops the least recently opened videos to keep within 2 GB", async () => {
    for (const name of ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k"])
      served[`/media/${name}.mp4`] = { bytes: 190 * MB };
    for (const name of ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j"]) {
      saveWatchedVideo(`/media/${name}.mp4`);
      await savedVideosSettled();
      vi.setSystemTime(Date.now() + 1000);
    }
    // 10 x 190 MB fit in 2 GB; "a" was opened again, so "b" is now the oldest.
    await openSavedVideo("/media/a.mp4");
    vi.setSystemTime(Date.now() + 1000);
    saveWatchedVideo("/media/k.mp4");
    await savedVideosSettled();

    expect(isSavedVideo("/media/a.mp4")).toBe(true);
    expect(isSavedVideo("/media/b.mp4")).toBe(false);
    expect(isSavedVideo("/media/k.mp4")).toBe(true);
    expect(await openSavedVideo("/media/b.mp4")).toBeNull();
    expect(savedCount()).toBe(10);
  });

  it("keeps under half of what the browser allows the site", async () => {
    vi.stubGlobal("navigator", {
      ...navigator,
      storage: { estimate: async () => ({ quota: 10 * MB, usage: 0 }) },
    });
    served["/media/a.mp4"] = { bytes: 3 * MB };
    served["/media/b.mp4"] = { bytes: 3 * MB };
    served["/media/c.mp4"] = { bytes: 6 * MB };
    saveWatchedVideo("/media/a.mp4");
    await savedVideosSettled();
    saveWatchedVideo("/media/b.mp4");
    saveWatchedVideo("/media/c.mp4");
    await savedVideosSettled();

    expect(isSavedVideo("/media/a.mp4")).toBe(false);
    expect(isSavedVideo("/media/b.mp4")).toBe(true);
    expect(isSavedVideo("/media/c.mp4")).toBe(false);
  });

  it("forgets every saved video", async () => {
    served["/shared/abc/video.mp4"] = { bytes: MB };
    saveWatchedVideo("/shared/abc/video.mp4");
    await savedVideosSettled();
    await forgetSavedVideos();

    expect(isSavedVideo("/shared/abc/video.mp4")).toBe(false);
    expect(savedCount()).toBe(0);
  });

  it("forgets the last person's videos when someone else signs in", async () => {
    served["/media/ad.mp4"] = { bytes: MB };
    await keepSavedVideosFor("one@example.com");
    saveWatchedVideo("/media/ad.mp4");
    await savedVideosSettled();

    await keepSavedVideosFor("one@example.com");
    expect(isSavedVideo("/media/ad.mp4")).toBe(true);
    await keepSavedVideosFor("two@example.com");
    expect(isSavedVideo("/media/ad.mp4")).toBe(false);
    expect(savedCount()).toBe(0);
  });

  it("forgets videos saved under nobody, after another tab signed out", async () => {
    served["/media/ad.mp4"] = { bytes: MB };
    await keepSavedVideosFor("one@example.com");
    await forgetSavedVideos();
    saveWatchedVideo("/media/ad.mp4");
    await savedVideosSettled();

    await keepSavedVideosFor("two@example.com");
    expect(isSavedVideo("/media/ad.mp4")).toBe(false);
  });

  it("does not count a first-frame picture as watching", async () => {
    // Room for 500 MB: half the site's quota.
    vi.stubGlobal("navigator", {
      ...navigator,
      storage: { estimate: async () => ({ quota: 1000 * MB, usage: 0 }) },
    });
    for (const name of ["b", "c", "e"]) served[`/media/${name}.mp4`] = { bytes: 200 * MB };
    for (const name of ["b", "c"]) {
      saveWatchedVideo(`/media/${name}.mp4`);
      await savedVideosSettled();
      vi.setSystemTime(Date.now() + 1000);
    }
    expect(await openSavedVideo("/media/b.mp4", { touch: false })).not.toBeNull();
    vi.setSystemTime(Date.now() + 1000);
    saveWatchedVideo("/media/e.mp4");
    await savedVideosSettled();

    expect(isSavedVideo("/media/b.mp4")).toBe(false);
    expect(isSavedVideo("/media/c.mp4")).toBe(true);
  });

  it("opens a video the store lost as not saved", async () => {
    served["/media/ad.mp4"] = { bytes: MB };
    saveWatchedVideo("/media/ad.mp4");
    await savedVideosSettled();
    fakeCaches.stores.clear();

    expect(await openSavedVideo("/media/ad.mp4")).toBeNull();
    expect(isSavedVideo("/media/ad.mp4")).toBe(false);
  });

  it("does nothing, and throws nothing, without Cache Storage", async () => {
    vi.stubGlobal("caches", undefined);
    served["/media/ad.mp4"] = { bytes: MB };
    saveWatchedVideo("/media/ad.mp4");
    await savedVideosSettled();

    expect(fetched).toEqual([]);
    expect(isSavedVideo("/media/ad.mp4")).toBe(false);
    expect(await openSavedVideo("/media/ad.mp4")).toBeNull();
    await forgetSavedVideos();
    await keepSavedVideosFor("one@example.com");
  });

  it("does nothing when Cache Storage throws", async () => {
    vi.stubGlobal("caches", {
      open: async () => {
        throw new DOMException("no", "SecurityError");
      },
      delete: async () => {
        throw new DOMException("no", "SecurityError");
      },
    });
    served["/media/ad.mp4"] = { bytes: MB };
    saveWatchedVideo("/media/ad.mp4");
    await savedVideosSettled();

    expect(isSavedVideo("/media/ad.mp4")).toBe(false);
    await forgetSavedVideos();
  });
});
