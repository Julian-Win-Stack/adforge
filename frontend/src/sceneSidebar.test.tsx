import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { AdsPanel, type PanelAd } from "./AdsPanel";
import { useSceneWork } from "./sceneWork";
import { SessionList, sessionTitle } from "./SessionList";
import type {
  Attachment,
  CardStartingPicture,
  CardVersion,
  Message,
  SentList,
  Session,
} from "./api";
import { EMPTY_SENT_LIST, sentListFixture } from "./sentListFixture";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

let seq = 0;

function said(
  attachments: Attachment[],
  suggested_note: Message["suggested_note"] = null,
  role: Message["role"] = "agent",
): Message {
  seq += 1;
  return {
    seq,
    role,
    level: "",
    text: "",
    created_at: "2026-10-18T10:00:00Z",
    attachments,
    step: null,
    suggested_note,
  };
}

function file(kind: Attachment["kind"], url: string, scene: number | null, version = "") {
  return { position: 1, kind, url, scene, version };
}

/** Two scenes with a picture and a clip each, made from those pictures. */
const SCENES = [
  said([file("picture", "/p1.png", 1)]),
  said([file("video", "/c1.mp4", 1, "v1")]),
  said([file("picture", "/p2.png", 2)]),
  said([file("video", "/c2.mp4", 2, "v1")]),
];
/** The ads panel as the chat holds it, opened on `scene` of an ad still being made, as when
 * the app asks the owner about that scene; its notes and clips kept beside it. */
function Panel({
  sessionId,
  messages,
  scene = 1,
}: {
  sessionId: string | null;
  messages: Message[];
  scene?: number;
}) {
  const work = useSceneWork({ sessionId, messages, watch: null });
  const first = work.byAd.get(1);
  if (!first) return null;
  const ad: PanelAd = { ad: 1, label: "Your ad", work: first, videos: [], cut: true };
  return (
    <AdsPanel
      id="results"
      sessionId={sessionId}
      ads={[ad]}
      shown={ad}
      onChoose={() => {}}
      onClose={() => {}}
      onMarkFix={() => {}}
      ask={{ ad: 1, scene, clip: null, request: scene }}
      earlier={null}
    />
  );
}

function showPanel(messages: Message[], scene = 1) {
  return render(<Panel sessionId={null} messages={messages} scene={scene} />);
}

test("the scene card shows why the scene was given up and what took its place", async () => {
  vi.stubGlobal("fetch", async () =>
    Response.json([
      {
        scene: 1,
        versions: [],
        gave_up: { reason: "The angle hides the shape.", alternative: "Use scene 2's close-up." },
      },
    ]),
  );
  render(<Panel sessionId="one" messages={SCENES} />);

  const card = within(screen.getByRole("article", { name: "Scene 1" }));
  expect(await card.findByText("Scene couldn't be made")).toBeTruthy();
  expect(card.getByText("The angle hides the shape.")).toBeTruthy();
  expect(card.getByText("Use scene 2's close-up.")).toBeTruthy();
});

test("the scene card shows four recorded tries and the kept clip's finding", async () => {
  const versions: CardVersion[] = Array.from({ length: 4 }, (_, index) => ({
    number: index + 1,
    clip: index + 1,
    label: `v${index + 1} first version`,
    picture: "/p1.png",
    url: `/clip-${index + 1}.mp4`,
    verdict: "fail",
    problem: "",
    in_ad: index === 1,
    free: index !== 1,
    status: index === 1 ? "kept" : null,
    still_wrong: index === 1 ? "The handle is briefly covered." : undefined,
  }));
  vi.stubGlobal("fetch", async () => Response.json([{ scene: 1, versions }]));
  render(<Panel sessionId="one" messages={SCENES} />);

  const card = within(screen.getByRole("article", { name: "Scene 1" }));
  const tries = within(await card.findByRole("list", { name: "Scene 1's clips" }));
  for (const number of [1, 2, 3, 4]) {
    expect(tries.getByRole("button", { name: new RegExp(`^Clip ${number},`) })).toBeTruthy();
  }
  expect(card.getByText("Kept with findings. The handle is briefly covered.")).toBeTruthy();
});

test("a single take stays on its card after checking while it awaits a choice", async () => {
  const version: CardVersion = {
    number: 1,
    label: "v1 first version",
    url: "/try-1.mp4",
    picture: "/start.png",
    verdict: "pass",
    problem: "",
    in_ad: false,
    free: true,
    status: null,
  };
  vi.stubGlobal("fetch", async () => Response.json([{ scene: 1, versions: [version] }]));
  const picture = said([file("picture", "/start.png", 1)]);
  render(<Panel sessionId="one" messages={[picture]} />);

  const card = within(screen.getByRole("article", { name: "Scene 1" }));
  const clip = await card.findByRole("button", { name: /^Clip 1,/ });
  await userEvent.click(clip);
  expect(card.getByRole("button", { name: "Use this in the ad" })).toBeTruthy();
});

test("a given-up remake explains its alternative beside the retained older clip", async () => {
  vi.stubGlobal("fetch", async () =>
    Response.json([
      {
        scene: 1,
        gave_up: {
          reason: "The new angle was cramped.",
          alternative: "Keep the wide shot.",
          kept_earlier: true,
        },
        versions: [
          {
            number: 1,
            label: "v1 first version",
            picture: "/p1.png",
            url: "/c1.mp4",
            verdict: "pass",
            problem: "",
            in_ad: true,
            free: false,
            status: "kept",
          },
        ],
      },
    ]),
  );
  render(<Panel sessionId="one" messages={SCENES} />);
  const card = within(screen.getByRole("article", { name: "Scene 1" }));
  expect(await card.findByText("Kept the earlier clip")).toBeTruthy();
  expect(card.getByText("Keep the wide shot.")).toBeTruthy();
});

test("kept starting and end pictures reach their scene during a remake without a new message", async () => {
  const first = { number: 1, url: "/p1.png", clips: [1], ends: [] };
  let pictures: CardStartingPicture[] = [first];
  vi.stubGlobal(
    "fetch",
    async () =>
      new Response(
        JSON.stringify([
          {
            scene: 1,
            pictures,
            versions: [
              {
                number: 1,
                label: "v1 first version",
                url: "/c1.mp4",
                picture: "/p1.png",
                verdict: "pass",
                problem: "",
                in_ad: true,
                free: false,
              },
            ],
          },
        ]),
      ),
  );
  const started: Message = {
    ...said([]),
    step: { scene: 1, kind: "clip", state: "started" },
  };
  const messages = [...SCENES, started];
  vi.useFakeTimers();
  try {
    const panel = render(<Panel sessionId="one" messages={messages} />);
    await act(() => vi.advanceTimersByTimeAsync(0));
    const card = within(screen.getByRole("article", { name: "Scene 1" }));

    pictures = [{ number: 2, url: "/p1-remade.png", clips: [], ends: [] }, first];
    await act(() => vi.advanceTimersByTimeAsync(2000));
    const remake = within(
      card.getByRole("listitem", { name: "Starting picture 2 and its end pictures" }),
    );
    expect(remake.getByRole("link", { name: "Starting picture 2" }).getAttribute("href")).toBe(
      "/p1-remade.png",
    );
    const oldTry = within(
      card.getByRole("listitem", { name: "Starting picture 1 and its end pictures" }),
    );
    expect(oldTry.getByText("Clip 1")).toBeDefined();

    pictures = [
      {
        number: 2,
        url: "/p1-remade.png",
        clips: [],
        ends: [{ number: 1, url: "/p1-end.png", clips: [] }],
      },
      first,
    ];
    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(remake.getByRole("link", { name: "End picture 1" }).getAttribute("href")).toBe(
      "/p1-end.png",
    );

    const ended: Message = { ...said([]), step: { scene: 1, kind: "clip", state: "made" } };
    panel.rerender(<Panel sessionId="one" messages={[...messages, ended]} />);
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(card.getByLabelText("Scene 1's clip").getAttribute("poster")).toBe("/p1.png");
  } finally {
    vi.useRealTimers();
  }
});

test("a starting picture appears beside a legacy clip filmed without one", async () => {
  vi.stubGlobal(
    "fetch",
    async () =>
      new Response(
        JSON.stringify([
          {
            scene: 1,
            pictures: [{ number: 1, url: "/new-start.png", clips: [], ends: [] }],
            versions: [
              {
                number: 1,
                label: "v1 first version",
                url: "/legacy.mp4",
                picture: null,
                verdict: "not_checked",
                problem: "",
                in_ad: true,
                free: false,
              },
            ],
          },
        ]),
      ),
  );
  const messages = [
    said([file("video", "/legacy.mp4", 1, "v1")]),
    { ...said([]), step: { scene: 1, kind: "clip", state: "started" } } satisfies Message,
  ];

  render(<Panel sessionId="one" messages={messages} />);

  const card = within(screen.getByRole("article", { name: "Scene 1" }));
  const picture = await card.findByRole("link", { name: "Starting picture 1" });
  expect(picture.querySelector("img")?.getAttribute("src")).toBe("/new-start.png");
  expect(card.getByLabelText("Scene 1's clip").getAttribute("poster")).toBeNull();
});

test("remake progress has its own line while the old clip and replacement picture stay visible", () => {
  const replacement = said([file("picture", "/p1-remade.png", 1)]);
  const started: Message = {
    ...said([]),
    step: { scene: 1, kind: "clip", state: "started" },
  };
  showPanel([...SCENES, replacement, started]);

  const card = within(screen.getByRole("article", { name: "Scene 1" }));
  const player = card.getByLabelText("Scene 1's clip");
  const picture = card.getByAltText("Scene 1's new starting picture");
  const progress = card.getByText("Being remade");
  const frame = player.closest(".scene-media");
  expect(frame?.contains(picture)).toBe(true);
  expect(frame?.contains(progress)).toBe(false);
});

test("each clip has a dedicated fullscreen button even in a narrow panel", async () => {
  showPanel(SCENES, 2);
  const card = screen.getByRole("article", { name: "Scene 2" });
  const player = within(card).getByLabelText("Scene 2's clip").parentElement!;
  const request = vi.fn().mockResolvedValue(undefined);
  player.requestFullscreen = request;

  await userEvent.click(within(card).getByRole("button", { name: "Watch scene 2 full screen" }));

  expect(request).toHaveBeenCalledOnce();
});

test("scene clips appear while checking and stay visible for a redo without another message", async () => {
  vi.useFakeTimers();
  try {
    const started = {
      ...said([]),
      step: { scene: 1, kind: "clip", state: "started" } as const,
    };
    const first: CardVersion = {
      number: 1,
      label: "v1 first version",
      url: "/first.mp4",
      picture: "/p1.png",
      verdict: "not_checked",
      status: "checking",
      problem: "",
      in_ad: false,
      free: false,
    };
    const second = { ...first, number: 2, label: "v2 new version", url: "/second.mp4" };
    let versions: CardVersion[] = [];
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify([{ scene: 1, versions }])));
    await act(async () => render(<Panel sessionId="one" messages={[started]} />));
    const card = within(screen.getByRole("article", { name: "Scene 1" }));
    expect(card.queryByLabelText("Scene 1's clip")).toBeNull();

    versions = [first];
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(card.getByText("Checking")).toBeTruthy();
    expect(card.getByText("Clip 1")).toBeTruthy();
    expect(card.getByLabelText("Scene 1's clip").getAttribute("src")).toBe("/first.mp4");

    versions = [
      { ...first, verdict: "fail", status: "redoing", problem: "The mug floats." },
      second,
    ];
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(card.getByText("Redoing")).toBeTruthy();
    expect(card.getByText("The mug floats.")).toBeTruthy();
    expect(card.getByText("Checking")).toBeTruthy();
    expect(card.getByText("Clip 2")).toBeTruthy();
    expect(card.getByLabelText("Scene 1's clip").getAttribute("src")).toBe("/second.mp4");

    versions = [
      { ...first, verdict: "fail", status: null, problem: "The mug floats." },
      { ...second, verdict: "pass", status: "kept", in_ad: true },
    ];
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(card.getByText("Kept")).toBeTruthy();
    expect(card.getByText("Clip 1")).toBeTruthy();
    expect(card.queryByText("Checking")).toBeNull();
  } finally {
    vi.useRealTimers();
  }
});

test("a live clip previews on the card while the earlier clip stays kept", async () => {
  const first: CardVersion = {
    number: 1,
    label: "v1",
    url: "/c1.mp4",
    picture: "/p1.png",
    status: "kept",
    verdict: "pass",
    problem: "",
    in_ad: true,
    free: false,
  };
  const second: CardVersion = {
    ...first,
    number: 2,
    label: "v2",
    url: "/new.mp4",
    status: "checking",
    verdict: "not_checked",
    in_ad: false,
    free: true,
  };
  vi.stubGlobal("fetch", async () => Response.json([{ scene: 1, versions: [first, second] }]));
  const started: Message = { ...said([]), step: { scene: 1, kind: "clip", state: "started" } };
  render(<Panel sessionId="one" messages={[...SCENES, started]} />);
  const card = within(screen.getByRole("article", { name: "Scene 1" }));
  expect((await card.findByLabelText("Scene 1's preview of clip 2")).getAttribute("src")).toBe(
    "/new.mp4",
  );
  expect(card.getByText("Kept")).toBeTruthy();
  const kept = card.getByRole("button", { name: /Clip 1, Kept/ });
  await userEvent.click(kept);
  expect(card.getByLabelText("Scene 1's clip").getAttribute("src")).toBe("/c1.mp4");
});

test.each([null, "kept"] as const)(
  "a finished card with one clip has no strip (%s)",
  async (status) => {
    const version: CardVersion = {
      number: 1,
      label: "v1",
      url: "/c1.mp4",
      picture: "/p1.png",
      status,
      verdict: "pass",
      problem: "",
      in_ad: status === "kept",
      free: false,
    };
    vi.stubGlobal("fetch", async () => Response.json([{ scene: 1, versions: [version] }]));
    render(<Panel sessionId="one" messages={SCENES} />);
    const card = within(screen.getByRole("article", { name: "Scene 1" }));
    await card.findByText(status === "kept" ? "Clip 1 · Kept" : "Clip 1");
    expect(card.queryByRole("list", { name: "Scene 1's clips" })).toBeNull();
  },
);

test("the sidebar carries each version's own timed captions when the owner previews another clip", async () => {
  const versions: CardVersion[] = [
    {
      number: 1,
      label: "v1 first version",
      url: "/c1.mp4",
      picture: "/p1.png",
      verdict: "pass",
      problem: "",
      in_ad: false,
      free: true,
      captions: [{ text: "First <mug> & lid.", start: 0.125, end: 2.75 }],
    },
    {
      number: 2,
      label: "v2 brighter",
      url: "/c1-new.mp4",
      picture: "/p1.png",
      verdict: "pass",
      problem: "",
      in_ad: true,
      free: false,
      captions: [{ text: "The new mug.", start: 1, end: 3.5 }],
    },
  ];
  vi.stubGlobal("fetch", async () => new Response(JSON.stringify([{ scene: 1, versions }])));
  render(<Panel sessionId="one" messages={SCENES} />);
  const card = screen.getByRole("article", { name: "Scene 1" });
  await within(card).findByText("v2 brighter");
  const current = within(card).getByLabelText("Scene 1's clip");
  const track = current.querySelector("track")!;
  expect(track.default).toBe(true);
  expect(decodeURIComponent(track.src)).toContain("00:00:01.000 --> 00:00:03.500");
  expect(decodeURIComponent(track.src)).toContain("The new mug.");

  await userEvent.click(within(card).getByRole("button", { name: "v1, passed the check" }));

  const previous = within(card).getByLabelText("Scene 1's v1");
  expect(previous.getAttribute("src")).toBe("/c1.mp4");
  const previousTrack = decodeURIComponent(previous.querySelector("track")!.src);
  expect(previousTrack).toContain("00:00:00.125 --> 00:00:02.750");
  expect(previousTrack).toContain("First &lt;mug&gt; &amp; lid.");
  expect(previousTrack).not.toContain("The new mug.");
});

test("a long version name stays on one line, its full name a hover away", () => {
  const long = "v2 He should actually be holding the brush in his left hand";
  showPanel([
    said([file("video", "/c1-a.mp4", 1, "v1 first version")]),
    said([file("video", "/c1.mp4", 1, long)]),
  ]);
  const label = within(screen.getByRole("article", { name: "Scene 1" })).getByText(long);
  expect(label.getAttribute("title")).toBe(long);
});

test("the note box grows to fit what is typed", async () => {
  vi.spyOn(HTMLTextAreaElement.prototype, "scrollHeight", "get").mockImplementation(function (
    this: HTMLTextAreaElement,
  ) {
    // Like a browser: a box never measures smaller than it is drawn.
    const drawn = parseInt(this.style.getPropertyValue("--note-height")) || 0;
    return Math.max(20 + 18 * this.value.split("\n").length, drawn);
  });
  showPanel(SCENES);
  const box = screen.getByRole("textbox", { name: "Note for scene 1" }) as HTMLTextAreaElement;

  // Enter adds the note; Shift+Enter starts a new line.
  await userEvent.type(
    box,
    "one{Shift>}{Enter}{/Shift}two{Shift>}{Enter}{/Shift}three{Shift>}{Enter}{/Shift}four",
  );
  expect(box.style.getPropertyValue("--note-height")).toBe("92px");

  await userEvent.type(box, "{Backspace}".repeat("\nthree\nfour".length));
  expect(box.value).toBe("one\ntwo");
  expect(box.style.getPropertyValue("--note-height")).toBe("56px");
});

test("a note the agent suggested is marked as suggested, until the owner writes their own", async () => {
  const suggested = [...SCENES, said([], { scene: 2, text: "Show the brush touching the shoe" })];
  const shown = showPanel(suggested, 1);
  expect(
    within(screen.getByRole("article", { name: "Scene 1" })).queryByText("Suggested"),
  ).toBeNull();
  shown.rerender(<Panel sessionId={null} messages={suggested} scene={2} />);
  const card = screen.getByRole("article", { name: "Scene 2" });
  const box = within(card).getByRole("textbox", {
    name: "Note for scene 2",
  }) as HTMLTextAreaElement;
  expect(box.value).toBe("Show the brush touching the shoe");
  expect(within(card).getByText("Suggested")).toBeTruthy();

  await userEvent.type(box, " please");
  expect(within(card).queryByText("Suggested")).toBeNull();
});

function sentClip(scene: number, sent: SentList) {
  return { ...file("video", `/c${scene}.mp4`, scene, "v1"), sent };
}

test("a clip's card shows nothing of what it was sent: its starting picture stays its poster", () => {
  showPanel([said([file("picture", "/p1.png", 1)]), said([sentClip(1, sentListFixture())])]);
  const card = screen.getByRole("article", { name: "Scene 1" });
  expect(within(card).getByLabelText("Scene 1's clip").getAttribute("poster")).toBe("/p1.png");
  expect(within(card).queryByRole("list", { name: "Pictures sent" })).toBeNull();
  expect(within(card).queryByRole("list", { name: "Video pieces sent" })).toBeNull();
  expect(within(card).queryByText(/Left out/)).toBeNull();
});

test("a clip with the empty sent list looks as it always did", () => {
  showPanel([said([file("picture", "/p1.png", 1)]), said([sentClip(1, EMPTY_SENT_LIST)])]);
  const card = screen.getByRole("article", { name: "Scene 1" });
  expect(within(card).queryByRole("list")).toBeNull();
  expect(within(card).queryByText(/Left out/)).toBeNull();
  expect(card.querySelector("video")?.getAttribute("poster")).toBe("/p1.png");
});

test("a clip with no starting picture gets the first picture it was sent as its poster", () => {
  showPanel([said([sentClip(1, sentListFixture())])]);
  const clip = screen.getByLabelText("Scene 1's clip");
  expect(clip.getAttribute("poster")).toBe("/media/jobs/fixture/library/14.jpg");
});

function session(name: string): Session {
  return { id: name, name, created_at: new Date().toISOString() };
}

test("a session named after a product link shows the product and the shop", () => {
  expect(
    sessionTitle(session("https://www.allbirds.com/products/mens-tree-runners?variant=4")),
  ).toBe("Mens Tree Runners · allbirds.com");
  expect(
    sessionTitle(
      session("https://www.amazon.com/Bamboo-Toothbrush-Pack/dp/B07X4Q2ABC make it fun"),
    ),
  ).toBe("Bamboo Toothbrush Pack · amazon.com");
  expect(sessionTitle(session("www.glossier.com/products/balm-dotcom.html"))).toBe(
    "Balm Dotcom · glossier.com",
  );
  expect(sessionTitle(session("https://shop.example.com/"))).toBe("shop.example.com");
  expect(
    sessionTitle(
      session("https://www.amazon.com/Bamboo-Toothbrush-Pack/dp/B07X4Q2ABC/ref=sr_1_5?k=brush"),
    ),
  ).toBe("Bamboo Toothbrush Pack · amazon.com");
  expect(sessionTitle(session("https://www.target.com/p/ninja-blender/-/A-87654321"))).toBe(
    "Ninja Blender · target.com",
  );
  expect(sessionTitle(session("https://www.ebay.com/itm/123456789"))).toBe("ebay.com");
  expect(sessionTitle(session("https://www.etsy.com/listing/123456/handmade-clay-mug"))).toBe(
    "Handmade Clay Mug · etsy.com",
  );
  expect(sessionTitle(session("https://müller.de/produkte/bürste"))).toBe("Bürste · müller.de");
});

test("a link the server cut short loses the cut word", () => {
  expect(
    sessionTitle(session("https://www.allbirds.com/products/womens-tree-runner-blizzard-sol…")),
  ).toBe("Womens Tree Runner Blizzard · allbirds.com");
  expect(sessionTitle(session("https://www.amazon.com/B…"))).toBe("amazon.com");
});

test("a session the owner named, or named from words, keeps its name", () => {
  expect(sessionTitle(session("Summer sneaker ad"))).toBe("Summer sneaker ad");
  expect(sessionTitle(session("Make me an ad for my mug"))).toBe("Make me an ad for my mug");
  expect(sessionTitle(session(""))).toBe("Untitled");
});

test("the sidebar lists sessions named after a link by their product", () => {
  render(
    <SessionList
      account={{ email: "owner@shop.example", is_staff: false }}
      onSignOut={() => {}}
      sessions={[session("https://www.allbirds.com/products/mens-tree-runners")]}
      folders={[]}
      openId={null}
      onOpen={() => {}}
      onNew={() => {}}
      onSessionSaved={() => {}}
      onSessionDeleted={() => {}}
      onCopied={() => {}}
      onFolderSaved={() => {}}
      onFolderRemoved={() => {}}
      onHide={() => {}}
    />,
  );
  expect(screen.getByRole("button", { name: "Mens Tree Runners · allbirds.com" })).toBeTruthy();
});

const QUESTION = "Could you send a short video of the lid being screwed onto the mug?";

/** Code's red line that the fixing agent asked the shop owner a question about scene 2. */
function asked(open = true): Message {
  return {
    ...said([]),
    role: "notice",
    level: "problem",
    text: "The fixing agent has a question for you about scene 2's clip. The question is on scene 2's card.",
    step: { scene: 2, kind: "clip", state: "made" },
    question: { scene: 2, text: QUESTION, open },
  };
}

test.each([true, false])("old scene questions never appear on the card (open: %s)", (open) => {
  showPanel([...SCENES, asked(open)], 2);
  const card = screen.getByRole("article", { name: "Scene 2" });
  expect(within(card).queryByRole("note", { name: "Question for you" })).toBeNull();
  expect(within(card).queryByText(QUESTION)).toBeNull();
  expect(within(card).getByRole("textbox", { name: "Note for scene 2" })).toBeTruthy();
});

// --- A scene of an ad still being made, as the panel shows it when the app asks about it ---

/** Opens the panel on `scene` of the ad `messages` tell of; `more` tells it more. */
function lookAt(scene: number, messages: Message[]) {
  let told = messages;
  const shown = render(<Panel sessionId={null} messages={told} scene={scene} />);
  return {
    more(...added: Message[]) {
      told = [...told, ...added];
      shown.rerender(<Panel sessionId={null} messages={told} scene={scene} />);
    },
  };
}

/** What scene `scene`'s card shows: its clip or picture, or "nothing" before either. */
function media(scene: number) {
  const card = screen.getByRole("article", { name: `Scene ${scene}` });
  const shown = card.querySelector(".scene-media video, .scene-media img");
  return shown?.getAttribute("src")?.replace(/#t=[\d.]+$/, "") ?? "nothing";
}

function card(scene: number) {
  return within(screen.getByRole("article", { name: `Scene ${scene}` }));
}

/** A message about a scene's step, carrying what it made. */
function stepped(
  scene: number,
  kind: "clip" | "starting_picture",
  state: "started" | "made" | "not_made",
  attachments: Attachment[] = [],
): Message {
  return {
    ...said(attachments, null, state === "made" ? "agent" : "notice"),
    step: { scene, kind, state },
  };
}

test("a later clip for a scene replaces the card's clip, the old one staying while it is made", () => {
  const scene2 = lookAt(2, [stepped(2, "clip", "made", [file("video", "/c2-a.mp4", 2)])]);
  expect(media(2)).toBe("/c2-a.mp4");

  scene2.more(stepped(2, "clip", "started"));
  expect(card(2).getByText("Being remade")).toBeTruthy();
  expect(media(2)).toBe("/c2-a.mp4");

  scene2.more(stepped(2, "clip", "made", [file("video", "/c2-b.mp4", 2)]));
  expect(media(2)).toBe("/c2-b.mp4");
  expect(card(2).queryByText("Being remade")).toBeNull();
});

test("a scene's card names the version it shows, the one gone back to too", () => {
  const scene2 = lookAt(2, [
    stepped(2, "clip", "made", [file("video", "/c2-a.mp4", 2, "v1 first version")]),
    stepped(2, "clip", "made", [file("video", "/c2-b.mp4", 2, "v2 black toilet")]),
  ]);
  expect(card(2).getByText("v2 black toilet")).toBeTruthy();

  // Going back shows the earlier clip again, as a version of its own.
  scene2.more(said([file("video", "/c2-a.mp4", 2, "v3 back to v1")]));
  expect(card(2).getByText("v3 back to v1")).toBeTruthy();
  expect(media(2)).toBe("/c2-a.mp4");

  // Going back after the line changed brings back only the picture: it is the newest
  // version, shown beside the clip it replaces until its own clip is made.
  scene2.more(said([file("picture", "/p2-b.png", 2, "v4 back to v2")]));
  expect(card(2).getByText("v4 back to v2")).toBeTruthy();
  expect(media(2)).toBe("/c2-a.mp4");
  expect(card(2).getByAltText("Scene 2's new starting picture")).toBeDefined();
});

test("a scene's card with only a picture names no version until the scene has a second one", () => {
  lookAt(1, [
    stepped(1, "starting_picture", "made", [file("picture", "/p1.png", 1, "v1 first version")]),
  ]);
  expect(card(1).getByAltText("Scene 1's starting picture")).toBeTruthy();
  expect(card(1).queryByText("v1 first version")).toBeNull();
});

test("a scene with a picture and no clip yet shows the picture, and its clip once made", () => {
  const scene1 = lookAt(1, [
    stepped(1, "starting_picture", "made", [file("picture", "/p1.png", 1)]),
  ]);
  expect(media(1)).toBe("/p1.png");
  expect(card(1).getByAltText("Scene 1's starting picture")).toBeDefined();

  scene1.more(stepped(1, "clip", "made", [file("video", "/c1.mp4", 1)]));
  expect(media(1)).toBe("/c1.mp4");
  // Until the clip loads, its first frame is the picture it was made from.
  expect(card(1).getByLabelText("Scene 1's clip").getAttribute("poster")).toBe("/p1.png");

  // A newer picture doesn't take the clip's place, nor become its first frame.
  scene1.more(stepped(1, "starting_picture", "made", [file("picture", "/p1-b.png", 1)]));
  expect(media(1)).toBe("/c1.mp4");
  expect(card(1).getByLabelText("Scene 1's clip").getAttribute("poster")).toBe("/p1.png");
  // The clip is now out of date: the card says so and shows the new picture beside it.
  expect(card(1).getByText("Waiting to finish")).toBeDefined();
  expect(card(1).getByAltText("Scene 1's new starting picture").getAttribute("src")).toBe(
    "/p1-b.png",
  );

  scene1.more(stepped(1, "clip", "made", [file("video", "/c1-b.mp4", 1)]));
  expect(media(1)).toBe("/c1-b.mp4");
  expect(card(1).queryByText("Waiting to finish")).toBeNull();
  expect(card(1).queryByAltText("Scene 1's new starting picture")).toBeNull();
});

test("a card says while its picture or clip is being made, until it is made or fails", () => {
  const started = [stepped(1, "starting_picture", "started"), stepped(2, "clip", "started")];
  const scene1 = lookAt(1, started);
  expect(card(1).getByText("Making the picture")).toBeTruthy();
  expect(media(1)).toBe("nothing");
  scene1.more(stepped(1, "starting_picture", "made", [file("picture", "/p1.png", 1)]));
  expect(card(1).queryByText("Making the picture")).toBeNull();
  cleanup();

  const scene2 = lookAt(2, started);
  expect(card(2).getByText("Making the clip")).toBeTruthy();
  expect(media(2)).toBe("nothing");
  // A step not made tells only its card; the chat's notice already says the clip failed.
  scene2.more(stepped(2, "clip", "not_made"));
  expect(card(2).queryByText("Making the clip")).toBeNull();
  expect(card(2).queryByText("Couldn't make the clip")).toBeNull();
});
