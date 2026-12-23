import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef, useState } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { listSessions, sendMessage } from "./api";
import { Composer } from "./Composer";
import { RepliesProvider } from "./Passages";
import { videoSeconds } from "./videoLength";
import { heardVideoLimits } from "./videoLimits";

// Big videos in the chat box (issue #1614, spec #1612): a video too long for the app to watch
// is refused the moment it is added, and a message with a video shows how far it has gone up.

/** Each video's length as the browser reads it, by name; any other is unread. */
let lengths: Record<string, number>;
let requests: FakeRequest[];

/** The browser's upload request, held so a test says how far it has got and how it ends. */
class FakeRequest {
  upload: { onprogress: ((event: Partial<ProgressEvent>) => void) | null } = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  ontimeout: (() => void) | null = null;
  status = 0;
  responseText = "";
  url = "";
  headers: Record<string, string> = {};
  body: FormData | null = null;

  constructor() {
    requests.push(this);
  }
  open(_method: string, url: string) {
    this.url = url;
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }
  getResponseHeader(name: string) {
    return name.toLowerCase() === "content-type" ? "application/json" : null;
  }
  send(body: FormData) {
    this.body = body;
  }

  progress(loaded: number, total: number) {
    act(() => this.upload.onprogress?.({ lengthComputable: true, loaded, total }));
  }
  async answer(status: number, body: unknown) {
    this.status = status;
    this.responseText = JSON.stringify(body);
    await act(async () => this.onload?.());
  }
  async fail() {
    await act(async () => this.onerror?.());
  }
}

beforeEach(() => {
  lengths = {};
  requests = [];
  vi.mocked(videoSeconds).mockImplementation(async (file) => lengths[file.name] ?? null);
  vi.stubGlobal("XMLHttpRequest", FakeRequest);
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json(sent(), { status: 201 })),
  );
  // jsdom draws no pictures; the previews only need a name to point at.
  URL.createObjectURL = vi.fn(() => "blob:preview");
  URL.revokeObjectURL = vi.fn();
  document.cookie = "csrftoken=token-1";
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  heardVideoLimits({ most_seconds: 180, most_bytes: 2_000_000_000 });
});

/** What the server answers for a message it took. */
function sent() {
  return {
    message: { seq: 1, role: "user", text: "here", photos: [], videos: [] },
    session: { id: "s1", paused: false },
  };
}

/** The real chat box, sending through the app's own call, as the chat holds it. */
function Box() {
  const thread = useRef<HTMLDivElement>(null);
  const [draft, setDraft] = useState("");
  return (
    <RepliesProvider messages={[]}>
      <div ref={thread} />
      <Composer
        thread={thread}
        text={draft}
        onChange={setDraft}
        onSend={async (text, files, as) => {
          await sendMessage("s1", text, files, as);
        }}
        working={false}
        placeholder="Message"
      />
    </RepliesProvider>
  );
}

/** A video file of `bytes`, without holding that many bytes. */
function video(name: string, bytes = 1000, type = "video/quicktime") {
  const file = new File(["clip"], name, { type });
  Object.defineProperty(file, "size", { value: bytes });
  return file;
}

test("a video longer than the app watches is refused the moment it is added", async () => {
  lengths["Full review.mov"] = 7 * 60 + 4;
  const user = userEvent.setup();
  render(<Box />);

  await user.upload(screen.getByLabelText("Photos"), video("Full review.mov"));

  expect((await screen.findByRole("alert")).textContent).toBe(
    "Full review.mov is 7 minutes long. The app watches videos up to 3 minutes. Cut it to the part that matters and add it again.",
  );
  expect(screen.queryByRole("img", { name: "Full review.mov" })).toBeNull();
  expect(screen.getByRole("button", { name: "Send" })).toHaveProperty("disabled", true);
});

test("a video just over the limit says its minutes and seconds", async () => {
  lengths["lid.mov"] = 200;
  const user = userEvent.setup();
  render(<Box />);

  await user.upload(screen.getByLabelText("Photos"), video("lid.mov"));

  expect((await screen.findByRole("alert")).textContent).toBe(
    "lid.mov is 3 min 20 s long. The app watches videos up to 3 minutes. Cut it to the part that matters and add it again.",
  );
});

test("a dropped or pasted video is checked the same way, and a short one goes in", async () => {
  lengths["long.mp4"] = 400;
  lengths["short.mp4"] = 40;
  render(<Box />);
  const box = screen.getByRole("form", { name: "Message box" });

  fireEvent.drop(box, {
    dataTransfer: { types: ["Files"], files: [video("long.mp4", 1000, "video/mp4")] },
  });
  expect((await screen.findByRole("alert")).textContent).toContain("long.mp4 is 7 minutes long.");

  fireEvent.paste(screen.getByLabelText("Message"), {
    clipboardData: {
      files: [video("short.mp4", 300_000_000, "video/mp4")],
      getData: () => "",
    },
  });
  expect(await screen.findByRole("img", { name: "short.mp4" })).toBeDefined();
  // A good video added after a refusal clears the old line.
  expect(screen.queryByRole("alert")).toBeNull();
});

test("the limits come from the server's chats", async () => {
  vi.mocked(fetch).mockResolvedValueOnce(
    Response.json([
      {
        id: "s1",
        name: "Mug",
        created_at: "2026-12-11T00:00:00Z",
        video_limits: { most_seconds: 60, most_bytes: 500_000_000 },
      },
    ]),
  );
  await listSessions();
  lengths["lid.mov"] = 90;
  const user = userEvent.setup();
  render(<Box />);

  await user.upload(screen.getByLabelText("Photos"), [
    video("lid.mov"),
    video("raw.mov", 600_000_000),
  ]);

  expect((await screen.findByRole("alert")).textContent).toBe(
    "lid.mov is 2 minutes long. The app watches videos up to 1 minute. Cut it to the part that matters and add it again. raw.mov is 600 MB. The app takes videos up to 500 MB. Cut it shorter and add it again.",
  );
});

test("a video whose length the browser can't read is added, and the server decides", async () => {
  const user = userEvent.setup();
  render(<Box />);

  await user.upload(screen.getByLabelText("Photos"), video("odd.mov", 250_000_000));

  expect(await screen.findByRole("img", { name: "odd.mov" })).toBeDefined();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a video past the 2 GB safety stop is refused with its size and the ceiling", async () => {
  const user = userEvent.setup();
  render(<Box />);

  await user.upload(screen.getByLabelText("Photos"), video("raw.mov", 2_400_000_000));

  expect((await screen.findByRole("alert")).textContent).toBe(
    "raw.mov is 2.4 GB. The app takes videos up to 2 GB. Cut it shorter and add it again.",
  );
  expect(screen.queryByRole("img", { name: "raw.mov" })).toBeNull();
  // Not even read: its size alone says no.
  expect(videoSeconds).not.toHaveBeenCalled();
});

test("while a message with a video sends, the video shows its percent and MB", async () => {
  lengths["Screen Recording.mov"] = 99;
  const user = userEvent.setup();
  render(<Box />);
  await user.type(screen.getByLabelText("Message"), "here is the setup video");
  await user.upload(screen.getByLabelText("Photos"), video("Screen Recording.mov", 340_000_000));
  await screen.findByRole("img", { name: "Screen Recording.mov" });

  await user.click(screen.getByRole("button", { name: "Send" }));
  const [request] = requests;
  expect(request.url).toBe("/api/sessions/s1/messages/");
  expect(request.headers["X-CSRFToken"]).toBe("token-1");
  expect(request.body?.get("text")).toBe("here is the setup video");
  expect((request.body?.get("videos") as File).name).toBe("Screen Recording.mov");

  request.progress(143_000_000, 340_000_000);
  // A long upload holds a deploy back, with no hand on the page.
  expect(vi.mocked(fetch).mock.calls.map(([url]) => url)).toContain("/api/touch/");

  const uploads = screen.getByRole("list", { name: "Uploads" });
  expect(within(uploads).getByText("Uploading 143 of 340 MB")).toBeDefined();
  expect(within(uploads).getByText(/Screen Recording\.mov/).textContent).toBe(
    "Screen Recording.mov · 1 min 39 s",
  );
  expect(screen.getByRole("progressbar", { name: "Uploaded" }).textContent).toBe("42%");

  await request.answer(201, sent());

  expect(screen.queryByRole("list", { name: "Uploads" })).toBeNull();
  expect(screen.queryByRole("img", { name: "Screen Recording.mov" })).toBeNull();
  expect(screen.getByLabelText("Message")).toHaveProperty("value", "");
});

test("each video of a message counts only its own bytes", async () => {
  const user = userEvent.setup();
  render(<Box />);
  await user.upload(screen.getByLabelText("Photos"), [
    video("a.mov", 100_000_000),
    video("b.mov", 300_000_000),
  ]);
  await screen.findByRole("img", { name: "b.mov" });
  await user.click(screen.getByRole("button", { name: "Send" }));

  requests[0].progress(200_000_000, 400_000_000);

  expect(screen.getByText("Uploading 100 of 100 MB")).toBeDefined();
  expect(screen.getByText("Uploading 100 of 300 MB")).toBeDefined();
  const rings = screen.getAllByRole("progressbar", { name: "Uploaded" });
  expect(rings.map((ring) => ring.textContent)).toEqual(["100%", "33%"]);
});

test("a failed upload keeps the words and the video in the box and says so plainly", async () => {
  const user = userEvent.setup();
  render(<Box />);
  await user.type(screen.getByLabelText("Message"), "here is the setup video");
  await user.upload(screen.getByLabelText("Photos"), video("clip.mov", 340_000_000));
  await screen.findByRole("img", { name: "clip.mov" });
  await user.click(screen.getByRole("button", { name: "Send" }));
  requests[0].progress(10_000_000, 340_000_000);

  await requests[0].fail();

  expect(screen.getByRole("alert").textContent).toBe(
    "The upload stopped before it finished. Your message is still here: send it again.",
  );
  expect(screen.getByLabelText("Message")).toHaveProperty("value", "here is the setup video");
  expect(screen.getByRole("img", { name: "clip.mov" })).toBeDefined();
  expect(screen.queryByRole("list", { name: "Uploads" })).toBeNull();
  expect(screen.getByRole("button", { name: "Send" })).toHaveProperty("disabled", false);
});

test("the box can't send while an added video's length is still read", async () => {
  let measured: (seconds: number | null) => void = () => {};
  vi.mocked(videoSeconds).mockImplementation(() => new Promise((resolve) => (measured = resolve)));
  const user = userEvent.setup();
  render(<Box />);
  await user.type(screen.getByLabelText("Message"), "here is the setup video");
  await user.upload(screen.getByLabelText("Photos"), video("clip.mov"));

  expect(screen.getByRole("button", { name: "Send" })).toHaveProperty("disabled", true);
  fireEvent.submit(screen.getByRole("form", { name: "Message box" }));
  expect(requests).toEqual([]);
  expect(fetch).not.toHaveBeenCalled();

  await act(async () => measured(40));
  expect(screen.getByRole("img", { name: "clip.mov" })).toBeDefined();
  await user.click(screen.getByRole("button", { name: "Send" }));
  expect((requests[0].body?.get("videos") as File).name).toBe("clip.mov");
});

test("adding a file after a failed upload keeps the line that says it stopped", async () => {
  const user = userEvent.setup();
  render(<Box />);
  await user.upload(screen.getByLabelText("Photos"), video("clip.mov"));
  await screen.findByRole("img", { name: "clip.mov" });
  await user.click(screen.getByRole("button", { name: "Send" }));
  await requests[0].fail();

  await user.upload(
    screen.getByLabelText("Photos"),
    new File(["front"], "front.png", { type: "image/png" }),
  );

  expect(screen.getByRole("alert").textContent).toBe(
    "The upload stopped before it finished. Your message is still here: send it again.",
  );
});

test("a message with photos only sends as it always has, with no upload line", async () => {
  const user = userEvent.setup();
  render(<Box />);
  await user.upload(
    screen.getByLabelText("Photos"),
    new File(["front"], "front.png", { type: "image/png" }),
  );
  await user.click(screen.getByRole("button", { name: "Send" }));

  expect(requests).toEqual([]);
  expect(fetch).toHaveBeenCalledWith(
    "/api/sessions/s1/messages/",
    expect.objectContaining({ method: "POST" }),
  );
});
