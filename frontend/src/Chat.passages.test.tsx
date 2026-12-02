import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message, PlanCard } from "./api";

const SOURCE = "For the opening:\nShow the  handle first. Then pour the coffee.";
const PASSAGE = "Show the  handle first.";
const CARD: PlanCard = {
  id: 50,
  opening: "Here are my ideas for the mug.",
  buy: "An everyday purchase.",
  pick_why: "Its lid is easy to show in one action.",
  questions: [
    {
      key: "plan",
      asks: "Which idea?",
      pick: 0,
      choices: [
        {
          kind: "Product demo",
          seconds: 15,
          title: "The morning pour",
          built_on: "A spill-proof lid.",
          opens: "Start on the ceramic handle.",
          why: "It shows what the mug is made of.",
        },
      ],
    },
  ],
  state: "open",
  answer: null,
};

afterEach(() => {
  cleanup();
  document.getSelection()?.removeAllRanges();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function message(seq: number, role: Message["role"], text: string): Message {
  return {
    seq,
    role,
    text,
    passages: [],
    text_after_passages: "",
    level: "",
    created_at: "2026-11-27T10:00:00Z",
    attachments: [],
    step: null,
    suggested_note: null,
  };
}

function select(start: Node, from: number, end: Node, to: number) {
  const range = document.createRange();
  range.setStart(start, from);
  range.setEnd(end, to);
  range.getBoundingClientRect = () => new DOMRect(100, 120, 140, 20);
  const selection = document.getSelection()!;
  selection.removeAllRanges();
  selection.addRange(range);
  fireEvent(document, new Event("selectionchange"));
}

function selectWords(source: HTMLElement, passage: string) {
  const text = source.firstChild as Text;
  const start = text.data.indexOf(passage);
  expect(start).toBeGreaterThanOrEqual(0);
  select(text, start, text, start + passage.length);
}

function chat(id: string) {
  return (
    <Chat
      key={id}
      sessionId={id}
      title="Mugs"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />
  );
}

function mockChat(options: { messages?: Message[]; refusal?: string } = {}) {
  const posted: { text: string; passages: { message: number; text: string; comment: string }[] }[] =
    [];
  const messages = options.messages ?? [message(1, "agent", SOURCE)];
  const forms: FormData[] = [];
  vi.spyOn(HTMLDivElement.prototype, "getBoundingClientRect").mockReturnValue(
    new DOMRect(0, 50, 900, 600),
  );
  vi.stubGlobal("fetch", async (url: string, request?: RequestInit) => {
    if (request?.method !== "POST") {
      const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
      return Response.json(
        messages.filter(({ seq }) => seq > after),
        { headers: { "X-Producer-Read-Up-To": String(messages.at(-1)?.seq ?? 0) } },
      );
    }
    let body: (typeof posted)[number];
    if (request.body instanceof FormData) {
      forms.push(request.body);
      body = {
        text: String(request.body.get("text")),
        passages: JSON.parse(String(request.body.get("passages"))),
      };
    } else {
      body = JSON.parse(String(request.body));
    }
    posted.push(body);
    if (options.refusal) return Response.json({ passages: options.refusal }, { status: 400 });
    return Response.json({
      session: { id: "session-1", name: "Mugs" },
      message: {
        ...message(10, "user", "All owner words as one string"),
        passages: body.passages.map((passage) => ({ ...passage, on_card: false })),
        text_after_passages: body.text,
      },
    });
  });
  return { posted, forms };
}

test("selects exact agent words, comments on them, and sends and shows the passage", async () => {
  const { posted } = mockChat();
  render(chat("session-1"));
  const source = await screen.findByText(/For the opening/);
  selectWords(source, PASSAGE);
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));

  const comment = screen.getByRole("textbox", { name: "Comment on passage 1" });
  expect(document.activeElement).toBe(comment);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Send" }).disabled).toBe(true);
  fireEvent.change(comment, { target: { value: "Use the blue one for this." } });
  await userEvent.type(screen.getByRole("textbox", { name: "Message" }), "Keep it simple.");
  await userEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(posted).toEqual([
    {
      text: "Keep it simple.",
      passages: [{ message: 1, text: PASSAGE, comment: "Use the blue one for this." }],
    },
  ]);
  const sent = (await screen.findByText("Use the blue one for this.")).closest("li")!;
  expect(within(sent).getByRole("blockquote").textContent).toBe(PASSAGE);
  expect(within(sent).getByText("Keep it simple.")).toBeTruthy();
  expect(within(sent).queryByText("All owner words as one string")).toBeNull();
  expect(within(sent).getByRole("button", { name: "Remove waiting message" })).toBeTruthy();
  expect(within(sent).queryByRole("button", { name: "Edit waiting message" })).toBeNull();
  await waitFor(() =>
    expect(screen.queryByRole("textbox", { name: /Comment on passage/ })).toBeNull(),
  );
  expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Message" }).value).toBe("");
});

test("selections inside and across bold words quote the same part of the stored message", async () => {
  const { posted } = mockChat({
    messages: [message(1, "agent", "Open with the **blue mug** next and finish.")],
  });
  render(chat("session-1"));
  const bold = await screen.findByText("blue mug");
  const before = screen.getByText("Open with the").firstChild!;
  const after = screen.getByText("next and finish.").firstChild!;

  select(before, "Open with ".length, after, " next".length);
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));
  select(bold.firstChild!, "blue ".length, bold.firstChild!, "blue mug".length);
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));
  const parent = bold.parentElement!;
  const index = [...parent.childNodes].indexOf(bold);
  select(parent, index, parent, index + 1);
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));

  const comments = ["Make this the opening.", "Use ours.", "Show the handle."];
  for (const [index, value] of comments.entries()) {
    fireEvent.change(screen.getByRole("textbox", { name: `Comment on passage ${index + 1}` }), {
      target: { value },
    });
  }
  await userEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(posted).toEqual([
    {
      text: "",
      passages: [
        { message: 1, text: "the **blue mug** next", comment: comments[0] },
        { message: 1, text: "mug", comment: comments[1] },
        { message: 1, text: "blue mug", comment: comments[2] },
      ],
    },
  ]);
});

test("selections in and across paragraphs, list items and table cells quote the stored words", async () => {
  const stored = [
    "Open on the *handle*.",
    "Then pour.",
    "- **Steam** rising",
    "| Ad | Opens on |\n| --- | --- |\n| The pour | Steam *rising* |",
  ].join("\n\n");
  const { posted } = mockChat({ messages: [message(1, "agent", stored)] });
  render(chat("session-1"));
  const open = (await screen.findByText("Open on the")).firstChild!;
  const pour = screen.getByText("Then pour.").firstChild!;
  const item = screen.getByText("rising", { selector: "li > span" }).firstChild!;
  const cell = screen.getByText("The pour").firstChild!;
  const rising = screen.getByText("rising", { selector: "em" }).firstChild!;

  select(open, "Open on ".length, pour, "Then".length);
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));
  select(item, " r".length, item, " rising".length);
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));
  select(cell, "The ".length, rising, "rising".length);
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));

  for (const number of [1, 2, 3]) {
    fireEvent.change(screen.getByRole("textbox", { name: `Comment on passage ${number}` }), {
      target: { value: `Note ${number}` },
    });
  }
  await userEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(posted[0].passages.map(({ text }) => text)).toEqual([
    "the *handle*.\n\nThen",
    "ising",
    "pour | Steam *rising",
  ]);
});

test("removes a draft and sends two commented passages with a file and no extra text", async () => {
  const { posted, forms } = mockChat({
    messages: [message(1, "agent", SOURCE), { ...message(2, "agent", ""), plan_card: CARD }],
  });
  render(chat("session-1"));
  const source = await screen.findByText(/For the opening/);
  for (const passage of [PASSAGE, "Then pour the coffee."]) {
    selectWords(source, passage);
    await userEvent.click(screen.getByRole("button", { name: "Reply" }));
  }
  const onCard = screen.getByText("Product demo");
  selectWords(onCard, "Product demo");
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));
  await userEvent.click(screen.getByRole("button", { name: "Remove passage 2" }));

  const send = screen.getByRole<HTMLButtonElement>("button", { name: "Send" });
  const comment = (number: number) =>
    screen.getByRole("textbox", { name: `Comment on passage ${number}` });
  fireEvent.change(comment(1), { target: { value: "Show the tall mug." } });
  expect(send.disabled).toBe(true);
  fireEvent.change(comment(2), { target: { value: "  " } });
  expect(send.disabled).toBe(true);
  fireEvent.change(comment(2), { target: { value: "Show the lid closing." } });
  const file = new File(["photo"], "mug.png", { type: "image/png" });
  await userEvent.upload(screen.getByLabelText("Photos"), file);
  expect(send.disabled).toBe(false);
  await userEvent.click(send);

  expect(posted).toEqual([
    {
      text: "",
      passages: [
        { message: 1, text: PASSAGE, comment: "Show the tall mug." },
        { message: 2, text: "Product demo", comment: "Show the lid closing." },
      ],
    },
  ]);
  expect(forms).toHaveLength(1);
  expect(forms[0].get("photos")).toBe(file);
  const sent = (await screen.findByText("Show the lid closing.")).closest("li")!;
  expect(
    within(sent)
      .getAllByRole("blockquote")
      .map((quote) => quote.textContent),
  ).toEqual([PASSAGE, "Product demo"]);
});

test("ignores notices, owner words, crossed fields and selections over the limit", async () => {
  const long = "a".repeat(2001);
  mockChat({
    messages: [
      message(1, "agent", SOURCE),
      message(2, "notice", "Reading the page"),
      message(3, "user", "Make it slow"),
      { ...message(4, "agent", long), plan_card: CARD },
    ],
  });
  render(chat("session-1"));
  const source = await screen.findByText(/For the opening/);
  const reply = () => screen.queryByRole("button", { name: "Reply" });
  selectWords(source, PASSAGE);
  expect(reply()).toBeTruthy();
  document.getSelection()!.removeAllRanges();
  fireEvent(document, new Event("selectionchange"));
  expect(reply()).toBeNull();

  for (const words of ["Reading the page", "Make it slow", long]) {
    selectWords(screen.getByText(words), words);
    expect(reply()).toBeNull();
  }
  const open = screen.getByText("Start on the ceramic handle.").firstChild as Text;
  const why = screen.getByText(CARD.pick_why!).firstChild as Text;
  select(open, 2, why, 5);
  expect(reply()).toBeNull();
});

test("replies to words in the card's opening and rows, and a selecting press ticks nothing", async () => {
  const opening = "My advice:\n- **Which mug.** The tall one, for its handle.";
  const { posted } = mockChat({
    messages: [
      message(1, "agent", SOURCE),
      { ...message(2, "agent", ""), plan_card: { ...CARD, opening } },
    ],
  });
  render(chat("session-1"));
  await screen.findByText(/For the opening/);
  const card = screen.getByRole("form", { name: "Ideas card" });
  const tall = screen.getByText(/The tall one/);
  expect(card.contains(tall)).toBe(false);
  selectWords(tall, "The tall one");
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));

  const row = within(card).getByRole("button", { name: "The morning pour", pressed: true });
  selectWords(within(row).getByText(CARD.pick_why!), "easy to show");
  fireEvent.click(row, { detail: 1 });
  expect(row.getAttribute("aria-pressed")).toBe("true");
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));

  fireEvent.change(screen.getByRole("textbox", { name: "Comment on passage 1" }), {
    target: { value: "Yes, the tall one." },
  });
  fireEvent.change(screen.getByRole("textbox", { name: "Comment on passage 2" }), {
    target: { value: "Show it." },
  });
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(posted).toEqual([
    {
      text: "",
      passages: [
        { message: 2, text: "The tall one", comment: "Yes, the tall one." },
        { message: 2, text: "easy to show", comment: "Show it." },
      ],
    },
  ]);
});

test("keeps the draft when the server refuses it and starts another session without it", async () => {
  const refusal = "That passage is no longer in the selected message.";
  mockChat({ refusal });
  const { rerender } = render(chat("session-1"));
  selectWords(await screen.findByText(/For the opening/), PASSAGE);
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));
  const comment = screen.getByRole<HTMLTextAreaElement>("textbox", {
    name: "Comment on passage 1",
  });
  fireEvent.change(comment, { target: { value: "Use our blue one." } });
  const extra = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Message" });
  fireEvent.change(extra, { target: { value: "One more thing." } });
  await userEvent.click(screen.getByRole("button", { name: "Send" }));

  expect((await screen.findByRole("alert")).textContent).toBe(refusal);
  expect(comment.value).toBe("Use our blue one.");
  expect(extra.value).toBe("One more thing.");
  expect(screen.getByRole("blockquote").textContent).toBe(PASSAGE);

  rerender(chat("session-2"));
  expect(screen.queryByRole("textbox", { name: "Comment on passage 1" })).toBeNull();
  expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Message" }).value).toBe("");
  await screen.findByText(/For the opening/);
});

test("offers no reply after ten passages are drafted", async () => {
  mockChat();
  render(chat("session-1"));
  const source = await screen.findByText(/For the opening/);
  for (let number = 0; number < 10; number++) {
    selectWords(source, PASSAGE);
    fireEvent.click(screen.getByRole("button", { name: "Reply" }));
  }
  expect(screen.getAllByRole("textbox", { name: /Comment on passage/ })).toHaveLength(10);
  selectWords(source, PASSAGE);
  expect(screen.queryByRole("button", { name: "Reply" })).toBeNull();
});
