import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Attachment, Message, SceneStep } from "./api";
import { ownerLinks } from "./ownerLinks";

const NOW = "2026-10-18T10:00:00Z";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** One message as the server sends it; `seq` is filled in by `session`. */
function said(
  role: Message["role"],
  text: string,
  more: Partial<Omit<Message, "seq" | "role" | "text">> = {},
): Omit<Message, "seq"> {
  return {
    role,
    text,
    level: role === "notice" ? "info" : "",
    created_at: NOW,
    attachments: [],
    step: null,
    suggested_note: null,
    ...more,
  };
}

function file(
  kind: Attachment["kind"],
  url: string,
  scene: number | null,
  version = "",
): Attachment {
  return { position: 1, kind, url, scene, version };
}

function started(scene: number, kind: SceneStep["kind"] = "starting_picture"): SceneStep {
  return { scene, kind, state: "started" };
}

function made(scene: number, kind: SceneStep["kind"]): SceneStep {
  return { scene, kind, state: "made" };
}

/** Opens a session whose server holds `messages`, numbered in order, and waits for them. */
async function session(
  messages: Omit<Message, "seq">[],
  stepLine: () => { place: string; action: string } | string | null = () => null,
  scenePlanVersion = "0",
  producerWorking: () => boolean = () => false,
) {
  const numbered = messages.map((message, index) => ({ ...message, seq: index + 1 }));
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    const line = stepLine();
    if (line && url.includes("/messages/")) {
      expect(new Headers(init?.headers).get("X-Step-Line-Format")).toBe("parts");
    }
    return Response.json(
      numbered.filter((message) => message.seq > after),
      {
        headers: {
          "X-Scene-Plan-Version": scenePlanVersion,
          ...(line === null ? {} : { "X-Step-Line": JSON.stringify(line) }),
          "X-Producer-Working": String(producerWorking()),
        },
      },
    );
  });
  render(
    <Chat
      sessionId="session-1"
      title="Shoes"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  // Every session here opens with the owner's words, so they on screen means the poll landed.
  // A link among them shows as a chip of its own name.
  const { words, links } = ownerLinks(numbered[0].text);
  await screen.findByText(words || links[0].label);
}

test("the poll starts and ends a quiet turn's waiting bubble without an agent message", async () => {
  let working = true;
  const opening = session(
    [said("user", "Draw the opening.")],
    () => null,
    "0",
    () => working,
  );
  expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull();
  await opening;

  const turn = screen.getByRole("group", { name: "The agent's turn" });
  expect(within(turn).getByText("The agent is working")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Pause" })).toBeTruthy();

  working = false;
  await waitFor(
    () => expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull(),
    {
      timeout: 3500,
    },
  );
  expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();
});

test("the chat offers a scene card while the first ad is being made", async () => {
  await session([
    said("user", "Draw the opening."),
    said("notice", "Making scene 1's starting picture.", { step: started(1) }),
  ]);
  await userEvent.click(screen.getByRole("button", { name: "Your ads · 1" }));
  await userEvent.click(screen.getByRole("button", { name: "Scene 1" }));
  const card = within(screen.getByRole("article", { name: "Scene 1" }));
  expect(card.getByText("Making the picture")).toBeTruthy();
});

test("a quiet give-up refreshes an open scene card after the last step stops", async () => {
  const starting = file("picture", "/start.png", 1);
  const rows = [
    said("user", "Only keep a take that shows it clearly."),
    said("agent", "", { attachments: [starting], step: made(1, "starting_picture") }),
  ].map((message, index) => ({ ...message, seq: index + 1 }));
  let revision = 0;
  vi.stubGlobal("fetch", async (url: string) => {
    const path = new URL(url, "http://x");
    if (path.pathname.endsWith("/scenes/")) {
      return Response.json([
        {
          scene: 1,
          picture: starting.url,
          versions: [],
          ...(revision
            ? { gave_up: { reason: "The shape was hidden.", alternative: "Use the close-up." } }
            : {}),
        },
      ]);
    }
    return Response.json(
      rows.filter((row) => row.seq > Number(path.searchParams.get("after") ?? 0)),
      { headers: { "X-Producer-Working": "false", "X-Scene-Card-Version": String(revision) } },
    );
  });
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await userEvent.click(await screen.findByRole("button", { name: "Your ads · 1" }));
  await userEvent.click(screen.getByRole("button", { name: "Scene 1" }));
  const card = within(screen.getByRole("article", { name: "Scene 1" }));
  expect(card.getByRole("img", { name: "Scene 1's starting picture" })).toBeTruthy();
  expect(card.queryByText("Scene couldn't be made")).toBeNull();

  revision = 1;
  expect(await card.findByText("Use the close-up.", {}, { timeout: 3500 })).toBeTruthy();
  expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull();
});

test("an unanswered Ideas card still waits for the owner after the Producer stops", async () => {
  await session(
    [
      said("user", "Make an ad."),
      said("agent", "", {
        plan_card: {
          id: 2,
          opening: "Here is an idea.",
          state: "open",
          answer: null,
          questions: [
            {
              key: "plan",
              asks: "Which idea?",
              pick: 0,
              choices: [
                {
                  title: "A quiet morning",
                  kind: "Daily routine",
                  why: "The cup's place makes it easy to see how it fits into a routine.",
                  opens: "The cup sits by the door.",
                  built_on: "One small moment.",
                  seconds: 15,
                },
              ],
            },
          ],
        },
      }),
    ],
    () => null,
    "0",
    () => false,
  );
  expect(screen.getByText("Waiting for your answer")).toBeTruthy();
  expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull();
});

test("the first screen has a message box without a footnote", () => {
  render(
    <Chat sessionId={null} title={null} sidebarOpen onShowSidebar={() => {}} onSent={() => {}} />,
  );

  expect(screen.getByRole("textbox", { name: "Message" })).toBeTruthy();
  expect(
    screen.queryByText("The agent only states what the page says, plus what you tell it."),
  ).toBeNull();
});

test("an open session has a message box without a footnote", async () => {
  await session([said("user", "Make an ad for my mug."), said("agent", "I'll take a look.")]);

  expect(screen.getByRole("textbox", { name: "Message" })).toBeTruthy();
  expect(
    screen.queryByText("The agent only states what the page says, plus what you tell it."),
  ).toBeNull();
});

test("only an unread owner message waits, until a poll says the Producer read it", async () => {
  const messages = [
    said("user", "Make an ad for my mug."),
    said("agent", "I’ll take a look."),
    said("user", "Keep it to ten seconds."),
    said("notice", "Reading the page."),
  ].map((message, index) => ({ ...message, seq: index + 1 }));
  let readUpTo = 1;
  vi.stubGlobal("fetch", async (url: string) => {
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    return Response.json(
      messages.filter((message) => message.seq > after),
      {
        headers: { "X-Producer-Read-Up-To": String(readUpTo) },
      },
    );
  });
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );

  // Dimmed, with no word beside it; a screen reader is told it waits.
  const waiting = (await screen.findByText("Waiting for the agent")).closest("li")!;
  expect(screen.getAllByText("Waiting for the agent")).toHaveLength(1);
  expect(waiting.textContent).toContain("Keep it to ten seconds.");
  expect(waiting.classList.contains("message-waiting")).toBe(true);
  expect(screen.queryByText("waiting")).toBeNull();

  readUpTo = 3;
  await waitFor(() => expect(screen.queryByText("Waiting for the agent")).toBeNull(), {
    timeout: 3000,
  });
  expect(screen.getAllByText("Keep it to ten seconds.")).toHaveLength(1);
  // Read: bright again, with the short fade.
  expect(waiting.classList.contains("message-waiting")).toBe(false);
  expect(waiting.classList.contains("message-waiting-read")).toBe(true);
  expect(screen.getByText("Make an ad for my mug.").closest("li")!.className).toBe("message user");
});

test("waiting owner messages can be edited or removed and lose their controls when read", async () => {
  let messages = [
    { ...said("user", "The ad is for a mug."), seq: 1 },
    { ...said("user", "Keep it to ten seconds."), seq: 2 },
    { ...said("user", "Actually, forget this note."), seq: 3 },
  ];
  let readUpTo = 1;
  let change = 0;
  vi.stubGlobal("fetch", async (raw: string, request?: RequestInit) => {
    const url = new URL(raw, "http://x");
    if (request?.method === "PATCH") {
      expect(url.pathname.endsWith("/messages/2/")).toBe(true);
      const { text } = JSON.parse(String(request.body)) as { text: string };
      const edited = { ...messages[1], text, change: ++change };
      messages = [messages[0], edited, messages[2]];
      return Response.json(edited);
    }
    if (request?.method === "DELETE") {
      expect(url.pathname.endsWith("/messages/3/")).toBe(true);
      messages = messages.filter(({ seq }) => seq !== 3);
      change++;
      readUpTo = 2;
      return new Response(null, { status: 204 });
    }
    const after = Number(url.searchParams.get("after") ?? 0);
    return Response.json(
      messages.filter(({ seq }) => seq > after),
      {
        headers: {
          "X-Producer-Read-Up-To": String(readUpTo),
          "X-Message-Change": String(change),
        },
      },
    );
  });
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );

  const first = (await screen.findByText("The ad is for a mug.")).closest("li")!;
  expect(within(first).queryByRole("button", { name: "Edit waiting message" })).toBeNull();
  const second = screen.getByText("Keep it to ten seconds.").closest("li")!;
  // A tap on the dimmed message keeps its Edit and Remove showing on a touch screen.
  await userEvent.click(screen.getByText("Keep it to ten seconds."));
  expect(second.classList.contains("message-waiting-open")).toBe(true);
  await userEvent.click(within(second).getByRole("button", { name: "Edit waiting message" }));
  const editor = within(second).getByRole("textbox", { name: "Edit message" });
  fireEvent.change(editor, { target: { value: "Keep it to fifteen seconds." } });
  await userEvent.click(within(second).getByRole("button", { name: "Save" }));
  await screen.findByText("Keep it to fifteen seconds.");
  expect(screen.queryByText("Keep it to ten seconds.")).toBeNull();

  const third = screen.getByText("Actually, forget this note.").closest("li")!;
  await userEvent.click(within(third).getByRole("button", { name: "Remove waiting message" }));
  await waitFor(() => expect(screen.queryByText("Actually, forget this note.")).toBeNull());

  await waitFor(() => expect(screen.queryByText("Waiting for the agent")).toBeNull(), {
    timeout: 3000,
  });
  expect(screen.queryByRole("button", { name: "Edit waiting message" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Remove waiting message" })).toBeNull();
});

test("a pasted page waits for its check even if the Producer read a later message", async () => {
  const messages = [
    said("user", "Stoneware mug. Holds 350 ml.", { pasted_page: true }),
    said("user", "Make it cheerful."),
  ].map((message, index) => ({ ...message, seq: index + 1 }));
  let pendingPastes = "1";
  vi.stubGlobal("fetch", async (url: string) => {
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    return Response.json(
      messages.filter((message) => message.seq > after),
      {
        headers: { "X-Producer-Read-Up-To": "2", "X-Pending-Pasted-Pages": pendingPastes },
      },
    );
  });
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );

  const waiting = await screen.findByText("Waiting for the agent");
  expect(screen.getAllByText("Waiting for the agent")).toHaveLength(1);
  expect(waiting.closest("li")?.textContent).toContain("Your product page");

  pendingPastes = "";
  await waitFor(() => expect(screen.queryByText("Waiting for the agent")).toBeNull(), {
    timeout: 3000,
  });
  expect(screen.getByRole("group", { name: "Your product page" })).toBeTruthy();
});

test("a long problem notice shows its first line, and the rest only on asking", async () => {
  const listed = Array.from({ length: 59 }, (_, i) => `- https://shop.example/p${i}.jpg: gone.`);
  await session([
    said("user", "https://shop.example/shoes"),
    said("notice", ["59 photos picked off the page couldn't be kept.", ...listed].join("\n"), {
      level: "problem",
    }),
  ]);

  expect(screen.getByText("59 photos picked off the page couldn't be kept.")).toBeTruthy();
  expect(screen.queryByText(/p0\.jpg/)).toBeNull();

  await userEvent.click(screen.getByRole("button", { name: "Show details" }));
  expect(screen.getByText(/p58\.jpg/)).toBeTruthy();

  await userEvent.click(screen.getByRole("button", { name: "Hide details" }));
  expect(screen.queryByText(/p0\.jpg/)).toBeNull();
});

test("a one-line notice has nothing to show or hide", async () => {
  await session([said("user", "Make it"), said("notice", "Making scene 1's starting picture.")]);
  expect(screen.getByText("Making scene 1's starting picture.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Show details" })).toBeNull();
});

test("consecutive routine notices share a single list", async () => {
  await session([
    said("user", "Make it"),
    said("notice", "One scene started"),
    said("notice", "Another scene started", { level: "" }),
    said("notice", "All scenes started"),
  ]);

  const list = screen.getByRole("list", { name: "Routine notices" });
  expect(
    within(list)
      .getAllByRole("listitem")
      .map((row) => row.textContent),
  ).toEqual(["One scene started", "Another scene started", "All scenes started"]);
});

test("a problem notice stays outside the routine lists on either side", async () => {
  await session([
    said("user", "Make it"),
    said("notice", "I read the page"),
    said("notice", "Please attach a product photo", { level: "problem" }),
    said("notice", "The page text is ready"),
  ]);

  const lists = screen.getAllByRole("list", { name: "Routine notices" });
  expect(lists.map((list) => list.textContent)).toEqual([
    "I read the page",
    "The page text is ready",
  ]);
  const problem = screen.getByText("Please attach a product photo");
  expect(problem.classList.contains("needs-you")).toBe(true);
  expect(lists.every((list) => !list.contains(problem))).toBe(true);
});

test("the producer's answer to the owner's notes brings no plan card and no yes button", async () => {
  await session([
    said("user", "Scene 2: he should scrub harder"),
    said("agent", "Scene 2 now scrubs harder. That cost $0.40."),
  ]);
  await screen.findByText("Scene 2 now scrubs harder. That cost $0.40.");

  expect(screen.queryByRole("button", { name: /^Yes/ })).toBeNull();
  expect(screen.queryByRole("group", { name: "Plan for your notes" })).toBeNull();
  expect(screen.queryByRole("group", { name: "Confirm the fix" })).toBeNull();
  expect(screen.getByRole("textbox", { name: "Message" })).toBeTruthy();
});

test("while a suggested note waits for the owner, the producer isn't said to be working", async () => {
  await session([
    said("user", "Yes"),
    said("notice", "The check didn't see the change. Say go ahead to try the note below.", {
      suggested_note: { scene: 2, text: "He scrubs the sole harder" },
    }),
  ]);

  expect(screen.queryByText("The agent is working")).toBeNull();
  expect(screen.getByText("Waiting for your answer")).toBeTruthy();
});

test("the producer is said to be working while it makes what the owner asked for", async () => {
  await session([
    said("user", "https://shop.example/shoes"),
    said("notice", "Making scene 1's starting picture.", { step: started(1) }),
  ]);

  expect(screen.getByText("Making scene pictures · 0 of 1 done")).toBeTruthy();
  expect(screen.queryByText("Waiting for your answer")).toBeNull();
});

test("before any scene is made, the status says the agent is working without an Agent label", async () => {
  await session(
    [said("user", "https://shop.example/shoes")],
    () => null,
    "0",
    () => true,
  );

  const working = screen.getByRole("group", { name: "The agent's turn" });
  expect(within(working).queryByText("Agent")).toBeNull();
  expect(within(working).getByText("The agent is working")).toBeTruthy();
});

test("the first page read shows each phase in the waiting bubble before there are scenes", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
  let line: string | null = "Fetching the page";
  await session(
    [said("user", "https://shop.example/shoes")],
    () => (line === null ? null : { place: "", action: line }),
    "0",
    () => true,
  );

  const working = screen.getByRole("group", { name: "The agent's turn" });
  expect(within(working).getByText(line)).toBeTruthy();
  for (const phase of [
    "Reading text and picking photos",
    "Noting the photos",
    "Watching the page's videos",
  ]) {
    line = phase;
    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(within(working).getByText(phase)).toBeTruthy();
  }
  expect(document.querySelector(".scene-card")).toBeNull();

  line = null;
  await act(() => vi.advanceTimersByTimeAsync(2000));
  expect(within(working).getByText("The agent is working")).toBeTruthy();
});

test("the first reply leaves the ideas step and message box active", async () => {
  await session(
    [
      said("user", "https://shop.example/shoes"),
      said("agent", "These are running shoes. Three ideas are on the way.", { first_reply: true }),
    ],
    () => ({ place: "", action: "Writing the ideas" }),
    "0",
    () => true,
  );

  expect(screen.getByText("These are running shoes. Three ideas are on the way.")).toBeTruthy();
  expect(screen.getByText("Writing the ideas")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Pause" })).toBeTruthy();
  expect(screen.getByRole("textbox", { name: "Message" }).hasAttribute("disabled")).toBe(false);
});

test(
  "an empty message poll updates the waiting bubble after the agent has answered",
  {
    timeout: 10000,
  },
  async () => {
    let line: { place: string; action: string } | null = {
      place: "Scene 2",
      action: "Filming clip 1",
    };
    await session([said("user", "Make it"), said("agent", "On it.")], () => line);

    const working = screen.getByRole("group", { name: "The agent's turn" });
    expect(within(working).getByText("Scene 2")).toBeTruthy();
    expect(within(working).getByText("Filming clip 1")).toBeTruthy();

    line = { place: "Scene 2", action: "Checking clip 1" };
    expect(await within(working).findByText(line.action, {}, { timeout: 3500 })).toBeTruthy();

    line = null;
    await waitFor(
      () => expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull(),
      {
        timeout: 3500,
      },
    );
  },
);

test("the waiting bubble names each ad as work moves between two ads", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
  let line: { place: string; action: string } | null = {
    place: "Ad 2 · scene 2",
    action: "Filming clip 1",
  };
  await session([said("user", "Make two ads."), said("agent", "I'll start both ads.")], () => line);

  const working = screen.getByRole("group", { name: "The agent's turn" });
  expect(within(working).getByText("Ad 2 · scene 2")).toBeTruthy();
  expect(within(working).getByText("Filming clip 1")).toBeTruthy();

  line = { place: "", action: "Joining ad 1" };
  await act(() => vi.advanceTimersByTimeAsync(2000));
  expect(within(working).getByText("Joining ad 1")).toBeTruthy();
  expect(within(working).queryByText("Ad 2 · scene 2")).toBeNull();

  line = null;
  await act(() => vi.advanceTimersByTimeAsync(2000));
  expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull();
});

test("joining the ad keeps the waiting bubble visible after the agent replies", async () => {
  await session(
    [said("user", "Join it"), said("agent", "I'll join the clips.")],
    () => "Joining the ad",
  );

  const working = screen.getByRole("group", { name: "The agent's turn" });
  expect(within(working).getByText("Joining the ad")).toBeTruthy();
});

test("while pictures are made, the agent's bubble counts the scenes done", async () => {
  await session([
    said("user", "https://shop.example/shoes"),
    said("notice", "Making scene 1's starting picture.", { step: started(1) }),
    said("notice", "Making scene 2's starting picture.", { step: started(2) }),
    said("agent", "", {
      attachments: [file("picture", "/media/s2.png", 2)],
      step: made(2, "starting_picture"),
    }),
  ]);

  expect(screen.getByText("Making scene pictures · 1 of 2 done")).toBeTruthy();
});

test("while clips are made, the agent's bubble counts the clips done", async () => {
  await session([
    said("user", "https://shop.example/shoes"),
    said("agent", "", {
      attachments: [file("picture", "/media/s1.png", 1)],
      step: made(1, "starting_picture"),
    }),
    said("agent", "", {
      attachments: [file("picture", "/media/s2.png", 2)],
      step: made(2, "starting_picture"),
    }),
    said("notice", "Making scene 1's clip.", { step: started(1, "clip") }),
    said("notice", "Making scene 2's clip.", { step: started(2, "clip") }),
  ]);

  expect(screen.getByText("Making scene clips · 0 of 2 done")).toBeTruthy();
});

test("after the agent answers, its bubble stays while a scene is still being made", async () => {
  await session([
    said("user", "https://shop.example/shoes"),
    said("notice", "Making scene 1's clip.", { step: started(1, "clip") }),
    said("agent", "Your clips are on their way."),
  ]);

  expect(screen.getByText("Making scene clips · 0 of 1 done")).toBeTruthy();
});

test("the status clock counts from the owner's last message and ticks each second", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(new Date(NOW));
  const sentAt = new Date(Date.now() - 74_000).toISOString();
  await session(
    [said("user", "https://shop.example/shoes", { created_at: sentAt })],
    () => null,
    "0",
    () => true,
  );

  const clock = screen.getByRole("timer");
  expect(clock.textContent).toBe("1:14");
  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(clock.textContent).toBe("1:15");
});

test("once the agent has answered and nothing is being made, its bubble goes", async () => {
  await session([said("user", "Hi"), said("agent", "Hello! Send me a product link.")]);
  await screen.findByText("Hello! Send me a product link.");

  expect(screen.queryByRole("timer")).toBeNull();
  expect(screen.queryByText("The agent is working")).toBeNull();
});

test("the finished ad stands out as the owner's ad, ready to download", async () => {
  await session([
    said("user", "Make it"),
    said("agent", "Here's your ad.", { attachments: [file("video", "/media/ad.mp4", null)] }),
  ]);

  const thread = screen.getByRole("list", { name: "Conversation" });
  expect(within(thread).getByRole("button", { name: /^Your ad/ }).textContent).toBe(
    "Your adWatchNew",
  );
  const ad = screen.getByRole("region", { name: "Your ads" });
  const download = within(ad).getByRole("link", { name: "Download" });
  expect(download.getAttribute("href")).toBe("/media/ad.mp4");
  expect(download.hasAttribute("download")).toBe(true);
});

test("a scene's picture and clip are captioned with the scene, never the version, and the clip's cover is the picture", async () => {
  await session([
    said("user", "Make it"),
    said("agent", "", {
      attachments: [file("picture", "/media/s3-v1.png", 3, "v1 Draw a vertical chest-level shot")],
      step: made(3, "starting_picture"),
    }),
    said("agent", "", {
      attachments: [file("picture", "/media/s3-v2.png", 3, "v2 black toilet")],
      step: made(3, "starting_picture"),
    }),
    said("agent", "Scene 3 is done.", {
      attachments: [file("video", "/media/s3.mp4", 3, "v2 black toilet")],
      step: made(3, "clip"),
    }),
  ]);

  expect(screen.getAllByText("Scene 3 picture")).toHaveLength(2);
  const clip = screen.getByLabelText("Video the agent made");
  expect(clip.closest("figure")?.textContent).toBe("Scene 3 clip");
  expect(clip.getAttribute("poster")).toBe("/media/s3-v2.png");
  expect(screen.queryByText(/v1|v2|Draw a vertical/)).toBeNull();
  expect(screen.queryByRole("group", { name: "Your ad" })).toBeNull();
});

test("in a chat with several ads a scene's caption names its ad", async () => {
  await session([
    said("user", "Make two ads"),
    said("agent", "", {
      ad: 1,
      attachments: [{ ...file("picture", "/media/a1-s1.png", 1, "v1"), ad: 1 }],
      step: made(1, "starting_picture"),
    }),
    said("agent", "", {
      ad: 2,
      attachments: [{ ...file("video", "/media/a2-s1.mp4", 1, "v1"), ad: 2 }],
      step: made(1, "clip"),
    }),
  ]);

  expect(screen.getByText("Ad 1 · Scene 1 picture")).toBeTruthy();
  expect(screen.getByText("Ad 2 · Scene 1 clip")).toBeTruthy();
});

test("the old and new clip a failed check shows are told apart", async () => {
  // As the backend posts it: a notice carrying the old clip then the new, with no scene, so
  // the scene's card keeps its newest; the scene is the suggested note's.
  await session([
    said("user", "Yes"),
    said(
      "notice",
      "Scene 2's new clip may not have your change: he doesn't scrub. Here are the old clip and the new one.",
      {
        level: "problem",
        attachments: [
          { ...file("video", "/media/s2-v1.mp4", null), position: 1 },
          { ...file("video", "/media/s2-v2.mp4", null), position: 2 },
        ],
        suggested_note: { scene: 2, text: "he doesn't scrub" },
      },
    ),
  ]);

  // Its own class: the scene card's media class squeezes a caption under a tall clip to nothing.
  const caption = screen.getByText("Scene 2 · old");
  expect(caption.closest("figure")?.className).toBe("chat-media");
  expect(screen.getByText("Scene 2 · new")).toBeTruthy();
  expect(screen.queryByRole("group", { name: "Your ad" })).toBeNull();
});

test("a clip made again from the same picture keeps that picture as its cover", async () => {
  await session([
    said("user", "Make it"),
    said("agent", "", {
      attachments: [file("picture", "/media/s3-v1.png", 3, "v1")],
      step: made(3, "starting_picture"),
    }),
    said("agent", "", {
      attachments: [file("video", "/media/s3-v1.mp4", 3, "v1")],
      step: made(3, "clip"),
    }),
    said("agent", "", {
      attachments: [file("video", "/media/s3-v2.mp4", 3, "v2 scrubs harder")],
      step: made(3, "clip"),
    }),
    said("agent", "A new picture for scene 3.", {
      attachments: [file("picture", "/media/s3-v3.png", 3, "v3 blue sink")],
      step: made(3, "starting_picture"),
    }),
  ]);

  const posters = screen
    .getAllByLabelText("Video the agent made")
    .map((clip) => clip.getAttribute("poster"));
  expect(posters).toEqual(["/media/s3-v1.png", "/media/s3-v1.png"]);
});

test("a suggested note while another scene is still being made keeps the producer working", async () => {
  await session([
    said("user", "Yes"),
    said("notice", "Remaking scene 4's clip.", { step: started(4, "clip") }),
    said("notice", "Scene 2's new clip may not have your change.", {
      suggested_note: { scene: 2, text: "He scrubs the sole harder" },
    }),
  ]);

  expect(screen.getByText("Making scene clips · 0 of 1 done")).toBeTruthy();
  expect(screen.queryByText("Waiting for your answer")).toBeNull();
});

test("a video with no scene that came with a scene step isn't taken for the finished ad", async () => {
  await session([
    said("user", "Make it"),
    said("agent", "", {
      attachments: [file("video", "/media/old-clip.mp4", null)],
      step: made(1, "clip"),
    }),
  ]);
  expect(screen.queryByRole("group", { name: "Your ad" })).toBeNull();
});

test("back-to-back notices that pictures started read as one line", async () => {
  await session([
    said("user", "Make it"),
    ...[1, 2, 3, 4, 5].map((scene) =>
      said("notice", `Making scene ${scene}'s starting picture.`, { step: started(scene) }),
    ),
    said("agent", "", {
      attachments: [1, 2, 3, 4].map((scene) => ({
        ...file("picture", `/media/s${scene}.png`, scene, "v1"),
        position: scene,
      })),
      step: made(1, "starting_picture"),
    }),
    said("notice", "Remaking scene 2's starting picture.", { step: started(2) }),
    said("notice", "Remaking scene 4's starting picture.", { step: started(4) }),
    said("notice", "Making scene 1's clip.", { step: started(1, "clip") }),
    said("notice", "Remaking scene 3's starting picture.", { step: started(3) }),
    said("notice", "Remaking scene 2's starting picture.", { step: started(2) }),
    said("notice", "Remaking scene 2's starting picture.", { step: started(2) }),
  ]);

  expect(screen.getByText("Making pictures for scenes 1-5")).toBeTruthy();
  expect(screen.queryByText("Making scene 3's starting picture.")).toBeNull();
  expect(screen.getByText("Remaking pictures for scenes 2, 4")).toBeTruthy();
  expect(screen.getByText("Making scene 1's clip.")).toBeTruthy();
  expect(screen.getByText("Remaking pictures for scenes 2-3")).toBeTruthy();
});

test("once a session has started, the message box asks for a message, not a product link", async () => {
  await session([said("user", "https://shop.example/shoes"), said("agent", "On it.")]);
  expect(screen.getByRole("textbox", { name: "Message" }).getAttribute("placeholder")).toBe(
    "Write a message…",
  );
});

/** The scrolling thread, sized as a real browser would lay it out: `height` of messages in a
 * `view`-tall window. jsdom lays nothing out, so the sizes are set by hand. */
function sizedThread(height: number, view: number) {
  const el = screen.getByRole("list", { name: "Conversation" }).closest(".thread") as HTMLElement;
  Object.defineProperty(el, "scrollHeight", { configurable: true, value: height });
  Object.defineProperty(el, "clientHeight", { configurable: true, value: view });
  const scrollTo = vi.fn();
  el.scrollTo = scrollTo as unknown as HTMLElement["scrollTo"];
  return { el, scrollTo };
}

/** The reader scrolls the thread to `top`. */
function scrollThread(el: HTMLElement, top: number) {
  el.scrollTop = top;
  fireEvent.scroll(el);
}

const arrow = () => screen.queryByRole("button", { name: "Scroll to the newest message" });

test("the down arrow shows only while the reader is scrolled up, and goes once they're back down", async () => {
  await session([said("user", "https://shop.example/shoes"), said("agent", "On it.")]);
  const { el } = sizedThread(2000, 500);

  scrollThread(el, 1500);
  expect(arrow()).toBeNull();

  scrollThread(el, 600);
  expect(arrow()).toBeTruthy();

  scrollThread(el, 1490);
  expect(arrow()).toBeNull();
});

test("clicking the down arrow glides to the newest message and follows it again", async () => {
  await session([said("user", "https://shop.example/shoes"), said("agent", "On it.")]);
  const { el, scrollTo } = sizedThread(2000, 500);
  scrollThread(el, 1500);
  scrollThread(el, 600);

  await userEvent.click(arrow() as HTMLElement);

  expect(scrollTo).toHaveBeenCalledWith({ top: 2000, behavior: "smooth" });
  expect(arrow()).toBeNull();
  // The glide's own scroll events, still short of the bottom, don't bring the arrow back.
  scrollThread(el, 900);
  expect(arrow()).toBeNull();
});

test.each(["wide", "narrow"])(
  "a watch notice opens its exact clip in the ads panel on a %s screen",
  async (width) => {
    if (width === "narrow") vi.stubGlobal("matchMedia", () => ({ matches: true }));
    const text = "Please watch scene 1's clip: I couldn't check whether it's right.";
    const messages = [
      said("user", "https://shop.example/shoes"),
      said("agent", "", { attachments: [file("video", "/old.mp4", 1, "v1")] }),
      said("agent", "", { attachments: [file("video", "/new.mp4", 1, "v2")] }),
      said("agent", "Here is the ad", { attachments: [file("video", "/ad.mp4", null)] }),
      said("notice", text, { watch: { scene: 1, clip: 11 } }),
    ].map((message, index) => ({ ...message, seq: index + 1 }));
    vi.stubGlobal("fetch", async (url: string) =>
      Response.json(
        url.endsWith("/scenes/")
          ? [
              {
                scene: 1,
                versions: [
                  {
                    number: 1,
                    label: "v1",
                    clip: 11,
                    url: "/old.mp4",
                    picture: null,
                    verdict: "unsure",
                    problem: "",
                    in_ad: false,
                    free: true,
                  },
                  {
                    number: 2,
                    label: "v2",
                    clip: 12,
                    url: "/new.mp4",
                    picture: null,
                    verdict: "pass",
                    problem: "",
                    in_ad: true,
                    free: false,
                  },
                ],
              },
            ]
          : messages,
      ),
    );
    render(
      <Chat
        sessionId="session-1"
        title="Shoes"
        sidebarOpen
        onShowSidebar={() => {}}
        onSent={() => {}}
      />,
    );
    await screen.findByRole("link", { name: "shop.example › …shoes" });
    // The ad is done: on a computer its panel shows at once, no scene open.
    expect(screen.queryByRole("region", { name: "Your ads" }) === null).toBe(width === "narrow");
    expect(screen.queryByRole("article", { name: "Scene 1" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: text }));
    const ad = screen.getByRole("region", { name: "Your ads" });
    const card = await within(ad).findByRole("article", { name: "Scene 1" });
    expect(within(card).getByLabelText("Scene 1's v1").getAttribute("src")).toBe("/old.mp4#t=0.1");
    expect(
      screen.getByRole("button", { name: text }).closest(".notice-message")?.querySelector("video"),
    ).toBeNull();
    // Back from the clip, a second tap on the notice shows it again.
    await userEvent.click(within(card).getByRole("button", { name: "Back" }));
    expect(within(card).queryByLabelText("Scene 1's v1")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: text }));
    expect(await within(card).findByLabelText("Scene 1's v1")).toBeTruthy();
  },
);

test("a watch notice waits for its clip to be published instead of playing a different version", async () => {
  const target = {
    number: 1,
    label: "v1",
    clip: 11,
    url: "/old.mp4",
    picture: null,
    verdict: "unsure",
    problem: "",
    in_ad: false,
    free: true,
  };
  const current = { ...target, number: 2, clip: 12, url: "/new.mp4", verdict: "pass", in_ad: true };
  let publish: ((response: Response) => void) | undefined;
  let asked = 0;
  const messages = [
    said("user", "https://shop.example/shoes"),
    said("agent", "", { attachments: [file("video", "/new.mp4", 1, "v2")] }),
    said("notice", "Please watch the earlier clip.", { watch: { scene: 1, clip: 11 } }),
  ].map((message, index) => ({ ...message, seq: index + 1 }));
  vi.stubGlobal("fetch", async (url: string) => {
    if (!url.endsWith("/scenes/")) return Response.json(messages);
    if (++asked === 1) return Response.json([{ scene: 1, versions: [current] }]);
    return new Promise<Response>((resolve) => {
      publish = resolve;
    });
  });
  render(
    <Chat
      sessionId="session-1"
      title="Shoes"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await screen.findByRole("link", { name: "shop.example › …shoes" });
  await userEvent.click(screen.getByRole("button", { name: "Please watch the earlier clip." }));
  const card = screen.getByRole("article", { name: "Scene 1" });
  expect(within(card).getByText("Loading this clip…")).toBeTruthy();
  expect(card.querySelector("video")).toBeNull();
  await waitFor(() => expect(publish).toBeDefined());
  publish!(Response.json([{ scene: 1, versions: [target, current] }]));
  await waitFor(() =>
    expect(within(card).getByLabelText("Scene 1's v1").getAttribute("src")).toBe("/old.mp4#t=0.1"),
  );
});

test("an open chat refreshes remapped and retired clips while old ad cuts keep their time", async () => {
  const original = [
    said("user", "Make an ad."),
    said("agent", "", {
      attachments: [{ ...file("video", "/retired.mp4", 1), finished_ad: false }],
      step: made(1, "clip"),
    }),
    said("agent", "", {
      attachments: [{ ...file("video", "/kept.mp4", 2), finished_ad: false }],
      step: made(2, "clip"),
    }),
    said("agent", "Here is the ad.", {
      attachments: [
        {
          ...file("video", "/ad.mp4", null),
          finished_ad: true,
          scene_times: [
            { scene: 1, start: 0, end: 3, current_scene: 1 },
            { scene: 2, start: 3, end: 6, current_scene: 2 },
          ],
        },
      ],
    }),
  ];
  const revised = [
    original[0],
    said("agent", "", {
      attachments: [{ ...file("video", "/retired.mp4", null), finished_ad: false }],
    }),
    said("agent", "", {
      attachments: [{ ...file("video", "/kept.mp4", 1), finished_ad: false }],
      step: made(1, "clip"),
    }),
    said("agent", "Here is the ad.", {
      attachments: [
        {
          ...file("video", "/ad.mp4", null),
          finished_ad: true,
          scene_times: [
            { scene: 1, start: 0, end: 3, current_scene: null },
            { scene: 2, start: 3, end: 6, current_scene: 1 },
          ],
        },
      ],
    }),
  ];
  let replanned = false;
  const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.endsWith("/scenes/")) return Response.json([]);
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    return Response.json(
      (replanned ? revised : original)
        .map((message, index) => ({ ...message, seq: index + 1 }))
        .filter((message) => message.seq > after),
      { headers: { "X-Scene-Plan-Version": replanned ? "12" : "0" } },
    );
  });
  try {
    render(
      <Chat
        sessionId="session-1"
        title="Mug"
        sidebarOpen
        onShowSidebar={() => {}}
        onSent={() => {}}
      />,
    );
    const ad = await screen.findByRole("region", { name: "Your ads" });
    const part = (name: string) => within(ad).getByRole("button", { name });
    const opened = () => ad.querySelector(".panel-scene") as HTMLElement | null;
    fireEvent.click(part("Scene 2, 0:03 to 0:06"));
    expect(within(opened()!).getByRole("article", { name: "Scene 2" })).toBeTruthy();
    replanned = true;
    // Replanned: the old cut's scene 2 is scene 1 now, and its scene 1 retired.
    await waitFor(() => expect(within(ad).queryByRole("article", { name: "Scene 2" })).toBeNull(), {
      timeout: 3500,
    });
    expect(
      screen
        .getAllByLabelText("Video the agent made")
        .some((video) => video.getAttribute("src") === "/retired.mp4"),
    ).toBe(true);

    const video = within(ad).getByLabelText("Your ad's video") as HTMLVideoElement;
    fireEvent.click(part("Scene 1, 0:00 to 0:03"));
    expect(video.currentTime).toBe(0);
    expect(part("Scene 1, 0:00 to 0:03").getAttribute("aria-pressed")).toBe("false");
    expect(opened()).toBeNull();
    fireEvent.click(part("Scene 2, 0:03 to 0:06"));
    expect(video.currentTime).toBe(3);
    expect(part("Scene 2, 0:03 to 0:06").getAttribute("aria-pressed")).toBe("true");
    expect(within(opened()!).getByRole("article", { name: "Scene 1" })).toBeTruthy();
    expect(opened()!.textContent).toContain("0:03–0:06");
  } finally {
    play.mockRestore();
  }
});

test("an older ad without cut identity lists the replanned scenes with no times to jump to", async () => {
  await session(
    [
      said("user", "Use a different opening."),
      said("agent", "Here is the old ad.", {
        attachments: [{ ...file("video", "/old-ad.mp4", null), finished_ad: true }],
      }),
      said("agent", "The new opening is filmed.", {
        attachments: [file("video", "/new-opening.mp4", 1)],
        step: made(1, "clip"),
      }),
    ],
    () => null,
    "12",
  );
  const ad = await screen.findByRole("region", { name: "Your ads" });
  const bar = within(ad).getByRole("group", { name: "Your ad's scenes" });
  expect(
    within(bar)
      .getAllByRole("button")
      .map((one) => one.getAttribute("aria-label")),
  ).toEqual(["Scene 1"]);
  const play = vi.spyOn(HTMLMediaElement.prototype, "play");
  fireEvent.click(within(bar).getByRole("button", { name: "Scene 1" }));
  expect(within(ad).getByRole("article", { name: "Scene 1" })).toBeTruthy();
  expect(play).not.toHaveBeenCalled();
});

test("agent replies draw paragraphs, headings, lists, tables, bold and italics", async () => {
  const owner = "Use **sage** for the mug.";
  const notice = "Working on **the mug**.";
  const reply = [
    "## Three ads",
    "Plan **Coffee on the go** and *A morning pour*.\nKeep _one_ colour.",
    "- **Which mug.** The tall one.\n- Which colour",
    "1. Film\n2. Cut",
    "| Ad | Opens on |\n| --- | --- |\n| **The pour** | Steam *rising* |\n| The lid | A click |",
    "5 * 3 and red | blue and snake_case.\n<b>word</b> <script>word</script> [link](https://example.test)",
  ].join("\n\n");
  await session([said("user", owner), said("notice", notice), said("agent", reply)]);

  const thread = within(screen.getByRole("list", { name: "Conversation" }));
  const agent = within(thread.getByText("Three ads").closest("li")!);
  const [heading, plan, prose] = agent.getAllByRole("paragraph");
  expect(heading.textContent).toBe("Three ads");
  expect(plan.textContent).toBe("Plan Coffee on the go and A morning pour.\nKeep one colour.");
  expect(within(plan).getByRole("strong").textContent).toBe("Coffee on the go");
  expect(
    within(plan)
      .getAllByRole("emphasis")
      .map((part) => part.textContent),
  ).toEqual(["A morning pour", "one"]);

  const [bullets, numbers] = agent.getAllByRole("list");
  expect(bullets.tagName).toBe("UL");
  expect(
    within(bullets)
      .getAllByRole("listitem")
      .map((item) => item.textContent),
  ).toEqual(["Which mug. The tall one.", "Which colour"]);
  expect(within(bullets).getByRole("strong").textContent).toBe("Which mug.");
  expect(numbers.tagName).toBe("OL");
  expect(
    within(numbers)
      .getAllByRole("listitem")
      .map((item) => item.textContent),
  ).toEqual(["Film", "Cut"]);

  const table = agent.getByRole("table");
  expect(
    within(table)
      .getAllByRole("row")
      .map((row) => [...row.children].map((cell) => cell.textContent)),
  ).toEqual([
    ["Ad", "Opens on"],
    ["The pour", "Steam rising"],
    ["The lid", "A click"],
  ]);
  expect(within(table).getAllByRole("columnheader")).toHaveLength(2);
  expect(within(table).getByRole("strong").textContent).toBe("The pour");
  expect(within(table).getByRole("emphasis").textContent).toBe("rising");
  expect(table.textContent).not.toContain("|");

  expect(prose.textContent).toBe(
    "5 * 3 and red | blue and snake_case.\n<b>word</b> <script>word</script> link",
  );
  expect(within(prose).getByRole("link", { name: "link" }).getAttribute("href")).toBe(
    "https://example.test",
  );
  expect(prose.querySelector("b, script, em, strong, code")).toBeNull();
  expect(thread.getByText(owner).textContent).toBe(owner);
  expect(thread.getByText(notice).textContent).toBe(notice);
});

test("messages show no You or Agent label, yet each is named by who wrote it", async () => {
  await session([said("user", "Make an ad for my mug."), said("agent", "I'll take a look.")]);

  const conversation = within(screen.getByRole("list", { name: "Conversation" }));
  expect(conversation.queryByText("You")).toBeNull();
  expect(conversation.queryByText("Agent")).toBeNull();
  expect(document.querySelector(".message svg")).toBeNull();
  expect(conversation.getByRole("listitem", { name: "Your message" }).textContent).toContain(
    "Make an ad for my mug.",
  );
  expect(conversation.getByRole("listitem", { name: "The agent's message" }).textContent).toContain(
    "I'll take a look.",
  );
});

test("links in the owner's message show as chips under the words", async () => {
  await session([
    said("user", "Make an ad for my tee."),
    said(
      "user",
      "Which of these should I use? https://www.trainshop.example/products/all-these-trains-tee https://trainshop.example/products/all-these-trains-hoodie www.trainshop.example.",
    ),
  ]);

  const mine = screen.getAllByRole("listitem", { name: "Your message" })[1];
  expect(within(mine).getByText("Which of these should I use?")).toBeTruthy();
  const chips = within(mine).getAllByRole("link");
  expect(chips.map((chip) => chip.textContent)).toEqual([
    "trainshop.example › …all-these-trains-tee",
    "trainshop.example › …all-these-trains-hoodie",
    "trainshop.example",
  ]);
  expect(chips.map((chip) => chip.getAttribute("href"))).toEqual([
    "https://www.trainshop.example/products/all-these-trains-tee",
    "https://trainshop.example/products/all-these-trains-hoodie",
    "https://www.trainshop.example",
  ]);
  expect(chips.map((chip) => chip.getAttribute("title"))).toEqual(
    chips.map((chip) => chip.getAttribute("href")),
  );
  for (const chip of chips) {
    expect(chip.getAttribute("target")).toBe("_blank");
    expect(chip.getAttribute("rel")).toContain("noreferrer");
  }
  expect(mine.textContent).not.toContain("https://");
});

test("a message that is only a link shows one chip and no empty bubble", async () => {
  vi.stubGlobal("fetch", async () =>
    Response.json([{ ...said("user", "https://shop.example/products/red-mug"), seq: 1 }]),
  );
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );

  const chip = await screen.findByRole("link", { name: "shop.example › …red-mug" });
  const mine = screen.getByRole("listitem", { name: "Your message" });
  expect(within(mine).getAllByRole("link")).toEqual([chip]);
  expect(mine.querySelector(".bubble")).toBeNull();
});

test("links in the agent's words are left as written", async () => {
  await session([
    said("user", "Make it"),
    said("agent", "I read https://shop.example/products/red-mug and it's a mug."),
  ]);

  const agent = screen.getByRole("listitem", { name: "The agent's message" });
  expect(agent.textContent).toContain(
    "I read https://shop.example/products/red-mug and it's a mug.",
  );
  expect(agent.querySelector(".link-chip")).toBeNull();
});

test("the agent can link to a guide with an explicit web link", async () => {
  await session([
    said("user", "Where is the guide?"),
    said(
      "agent",
      "See [**the care guide**](https://shop.example/care). [Unsafe](javascript:alert%281%29)",
    ),
  ]);

  const agent = screen.getByRole("listitem", { name: "The agent's message" });
  const guide = within(agent).getByRole("link", { name: "the care guide" });
  expect(guide.getAttribute("href")).toBe("https://shop.example/care");
  expect(guide.querySelector("strong")?.textContent).toBe("the care guide");
  expect(within(agent).getAllByRole("link")).toEqual([guide]);
  expect(agent.textContent).toContain("[Unsafe](javascript:alert%281%29)");
});

test("a chat not yet started is titled New chat, and the list comes back with Show chats", async () => {
  const shown = vi.fn();
  render(
    <Chat
      sessionId={null}
      title={null}
      sidebarOpen={false}
      onShowSidebar={shown}
      onSent={() => {}}
    />,
  );

  expect(document.querySelector(".chat-title")?.textContent).toBe("New chat");
  await userEvent.click(screen.getByRole("button", { name: "Show chats" }));
  expect(shown).toHaveBeenCalled();
});

/** A chat whose server holds `messages` and says whether the agent works and the pause holds.
 * Sending adds the owner's message, unread; pausing turns the pause on. A held send or pause
 * waits for the returned `release`. */
async function boxSession({
  messages,
  stepLine = null,
  paused = false,
  failWith = null,
  draftFails = false,
}: {
  messages: Omit<Message, "seq">[];
  stepLine?: string | null;
  paused?: boolean;
  failWith?: string | null;
  draftFails?: boolean;
}) {
  const held = messages.map((message, index) => ({ ...message, seq: index + 1 }));
  const state = {
    paused,
    readUpTo: held.length,
    requests: [] as string[],
    drafts: [] as unknown[],
  };
  let hold: Promise<void> | null = null;
  let release = () => {};
  vi.stubGlobal("fetch", async (raw: string, init?: RequestInit) => {
    const url = new URL(raw, "http://x");
    if (init?.method === "PUT") {
      state.requests.push(`PUT ${url.pathname}`);
      state.drafts.push(JSON.parse(String(init.body)));
      return draftFails
        ? Response.json({ detail: "boom" }, { status: 500 })
        : new Response(null, { status: 204 });
    }
    if (init?.method === "POST") {
      state.requests.push(`POST ${url.pathname}`);
      if (hold) await hold;
      if (failWith) return Response.json({ detail: failWith }, { status: 400 });
      if (url.pathname.endsWith("/pause/")) {
        state.paused = true;
        return Response.json({ paused: true });
      }
      const { text } = JSON.parse(String(init.body)) as { text: string };
      const message = { ...said("user", text), seq: held.length + 1 };
      held.push(message);
      return Response.json({ message, session: { id: "session-1", paused: false } });
    }
    const after = Number(url.searchParams.get("after") ?? 0);
    return Response.json(
      held.filter((message) => message.seq > after),
      {
        headers: {
          "X-Producer-Read-Up-To": String(state.readUpTo),
          "X-Producer-Working": String(stepLine !== null),
          "X-Session-Paused": state.paused ? "true" : "false",
          ...(stepLine === null
            ? {}
            : { "X-Step-Line": JSON.stringify({ place: "", action: stepLine }) }),
        },
      },
    );
  });
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await screen.findByText(held[0].text);
  return {
    state,
    holdRequests() {
      hold = new Promise((done) => (release = done));
      return () => release();
    },
  };
}

/** The message box's one round button on the right. */
function boxButton() {
  const buttons = document.querySelectorAll<HTMLButtonElement>(".composer-row > button");
  expect(buttons).toHaveLength(2);
  return buttons[1];
}

test("the message box has a + button for photos and no hint or second button", async () => {
  await boxSession({ messages: [said("user", "Make an ad for my mug.")] });

  expect(screen.queryByText("Enter to send")).toBeNull();
  const [plus] = document.querySelectorAll<HTMLButtonElement>(".composer-row > button");
  expect(plus.getAttribute("aria-label")).toBe("Attach photos");
  const photos = screen.getByLabelText<HTMLInputElement>("Photos");
  await userEvent.upload(photos, new File(["x"], "mug.png", { type: "image/png" }));
  expect(screen.getByRole("img", { name: "mug.png" }).getAttribute("title")).toBe("mug.png");
  expect(within(plus).queryByText("1")).toBeNull();
  expect(document.querySelector(".composer .chip")).toBeNull();
});

test("idle with something typed: a white up arrow that sends", async () => {
  const { state } = await boxSession({
    messages: [said("user", "Make an ad for my mug."), said("agent", "Here it is.")],
  });
  const box = screen.getByRole("textbox", { name: "Message" });

  await userEvent.type(box, "Make it shorter");
  expect(boxButton().getAttribute("aria-label")).toBe("Send");
  expect(boxButton().dataset.look).toBe("send");
  expect(boxButton().disabled).toBe(false);
  await userEvent.click(boxButton());

  await screen.findByText("Make it shorter");
  expect(state.requests).toEqual(["POST /api/sessions/session-1/messages/"]);
});

test("idle with an empty box: a grey up arrow that cannot be pressed", async () => {
  await boxSession({
    messages: [said("user", "Make an ad for my mug."), said("agent", "Here it is.")],
  });

  expect(boxButton().getAttribute("aria-label")).toBe("Send");
  expect(boxButton().dataset.look).toBe("send");
  expect(boxButton().disabled).toBe(true);
});

test("working with an empty box: a square that pauses, and the paused look at once", async () => {
  const { state, holdRequests } = await boxSession({
    messages: [said("user", "Make an ad for my mug.")],
    stepLine: "Writing the ideas",
  });

  expect(boxButton().getAttribute("aria-label")).toBe("Pause");
  expect(boxButton().title).toBe("Stop starting new work until you write");
  expect(boxButton().dataset.look).toBe("pause");
  const release = holdRequests();
  await userEvent.click(boxButton());
  // Paused at once, before the request answers: the box offers Send, and the step line goes.
  expect(boxButton().getAttribute("aria-label")).toBe("Send");
  expect(screen.queryByText("Writing the ideas")).toBeNull();
  await userEvent.click(boxButton());
  release();

  await waitFor(() => expect(state.requests).toEqual(["POST /api/sessions/session-1/pause/"]));
  expect(boxButton().getAttribute("aria-label")).toBe("Send");
});

test("working: typing turns the square into the return arrow, which sends a dimmed message", async () => {
  const { state } = await boxSession({
    messages: [said("user", "Make an ad for my mug.")],
    stepLine: "Writing the ideas",
  });
  const box = screen.getByRole("textbox", { name: "Message" });

  await userEvent.type(box, "M");
  expect(boxButton().getAttribute("aria-label")).toBe("Send, the agent reads it next");
  expect(boxButton().dataset.look).toBe("queue");
  await userEvent.clear(box);
  expect(boxButton().getAttribute("aria-label")).toBe("Pause");
  await userEvent.type(box, "Make it blue");
  await userEvent.click(boxButton());

  const sent = (await screen.findByText("Make it blue")).closest("li")!;
  expect(state.requests).toEqual(["POST /api/sessions/session-1/messages/"]);
  expect(sent.classList.contains("message-waiting")).toBe(true);
  expect(within(sent).getByText("Waiting for the agent")).toBeTruthy();
  expect(boxButton().getAttribute("aria-label")).toBe("Pause");
});

test("working with the pause not offered and an empty box: a grey up arrow, off", async () => {
  await boxSession({
    messages: [said("user", "Make an ad for my mug.")],
    stepLine: "Making scene 1's picture",
    paused: true,
  });

  expect(boxButton().getAttribute("aria-label")).toBe("Send");
  expect(boxButton().dataset.look).toBe("send");
  expect(boxButton().disabled).toBe(true);
});

test("a pause that fails says why in the box", async () => {
  await boxSession({
    messages: [said("user", "Make an ad for my mug.")],
    stepLine: "Writing the ideas",
    failWith: "Nothing is running to pause.",
  });

  await userEvent.click(boxButton());

  expect((await screen.findByRole("alert")).textContent).toBe("Nothing is running to pause.");
});

/** An open Ideas card with one question after the ideas. */
const OPEN_IDEAS = said("agent", "", {
  plan_card: {
    id: 2,
    opening: "Here are three ideas.",
    buy: "A gift.",
    pick_why: "Gifts sell it.",
    state: "open",
    answer: null,
    questions: [
      {
        key: "plan",
        asks: "Which idea?",
        pick: 0,
        choices: ["A quiet morning", "First frost", "A gift"].map((title) => ({
          title,
          kind: "Daily routine",
          why: "",
          opens: `${title} opens it.`,
          built_on: "One small moment.",
          seconds: 15,
        })),
      },
      { key: "question_1", asks: "Show a hand?", choices: ["Yes", "No"], pick: 0 },
    ],
  },
});

test("a chat message sent with an Ideas card open keeps the card's answers first", async () => {
  const { state } = await boxSession({
    messages: [said("user", "Make an ad for my mug."), OPEN_IDEAS],
  });
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  await userEvent.click(card.getByRole("button", { name: /First frost/ }));
  await userEvent.click(card.getByRole("button", { name: "Next" }));
  await userEvent.click(card.getByRole("radio", { name: "No" }));

  await userEvent.type(screen.getByRole("textbox", { name: "Message" }), "Make it at night");
  await userEvent.click(boxButton());

  await screen.findByText("Make it at night");
  expect(state.requests).toEqual([
    "PUT /api/sessions/session-1/plan-cards/2/draft/",
    "POST /api/sessions/session-1/messages/",
  ]);
  expect(state.drafts).toEqual([
    { ideas: [0, 1], choices: { question_1: 1 }, answered: ["question_1"], own_ticks: true },
  ]);
});

test("a failed save of the card's answers still sends the message", async () => {
  const { state } = await boxSession({
    messages: [said("user", "Make an ad for my mug."), OPEN_IDEAS],
    draftFails: true,
  });

  await userEvent.type(screen.getByRole("textbox", { name: "Message" }), "Make it at night");
  await userEvent.click(boxButton());

  await screen.findByText("Make it at night");
  expect(state.requests).toEqual([
    "PUT /api/sessions/session-1/plan-cards/2/draft/",
    "POST /api/sessions/session-1/messages/",
  ]);
});

test("with no Ideas card open, a chat message saves no card answers", async () => {
  const answered = structuredClone(OPEN_IDEAS);
  answered.plan_card!.state = "answered";
  const { state } = await boxSession({
    messages: [said("user", "Make an ad for my mug."), answered],
  });

  await userEvent.type(screen.getByRole("textbox", { name: "Message" }), "Make it at night");
  await userEvent.click(boxButton());

  await screen.findByText("Make it at night");
  expect(state.requests).toEqual(["POST /api/sessions/session-1/messages/"]);
});

test("with nothing ticked or tapped on the card, a chat message still goes", async () => {
  const { state } = await boxSession({
    messages: [said("user", "Make an ad for my mug."), OPEN_IDEAS],
  });
  const card = within(screen.getByRole("form", { name: "Ideas card" }));
  // The agent's pick unticked: no idea ticked at all.
  await userEvent.click(card.getByRole("button", { name: /A quiet morning/ }));
  await userEvent.click(card.getByRole("button", { name: "Next question" }));
  expect(card.getByText("Show a hand?")).toBeTruthy();

  await userEvent.type(screen.getByRole("textbox", { name: "Message" }), "The first one, no hand");
  await userEvent.click(boxButton());

  await screen.findByText("The first one, no hand");
  expect(state.requests).toEqual([
    "PUT /api/sessions/session-1/plan-cards/2/draft/",
    "POST /api/sessions/session-1/messages/",
  ]);
  expect(state.drafts).toEqual([
    { ideas: [], choices: { question_1: 0 }, answered: [], own_ticks: true },
  ]);
});
