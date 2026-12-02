import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { CardPlan, Message, PlanCard } from "./api";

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
const STORED = [
  "Open on the *handle*.",
  "Then **pour** slowly.",
  "- **Steam** rising",
  "| Ad | Opens on |\n| --- | --- |\n| The pour | Steam *rising* |",
].join("\n\n");

// The window and the size of a floating thing, as a browser would measure them.
let floatingSize = { width: 80, height: 30 };
beforeEach(() => {
  floatingSize = { width: 80, height: 30 };
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(
    () => floatingSize.width,
  );
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(
    () => floatingSize.height,
  );
  vi.stubGlobal("innerWidth", 1000);
  vi.stubGlobal("innerHeight", 700);
});

afterEach(() => {
  cleanup();
  document.getSelection()?.removeAllRanges();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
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

function select(
  start: Node,
  from: number,
  end: Node,
  to: number,
  box = new DOMRect(100, 120, 140, 20),
) {
  const range = document.createRange();
  range.setStart(start, from);
  range.setEnd(end, to);
  range.getBoundingClientRect = () => box;
  range.getClientRects = () => [box] as unknown as DOMRectList;
  const selection = document.getSelection()!;
  selection.removeAllRanges();
  selection.addRange(range);
  fireEvent(document, new Event("selectionchange"));
}

/** Selects words drawn in one text node under `root`, found afresh: marks redraw the words. */
function selectWords(root: HTMLElement, passage: string) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const text = node as Text;
    const start = text.data.indexOf(passage);
    if (start >= 0) return select(text, start, text, start + passage.length);
  }
  throw new Error(`No drawn text holds "${passage}".`);
}

/** Presses the Reply pill, writes the note and presses Enter. */
async function reply(note = "") {
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));
  const field = screen.getByRole("textbox", { name: "Note" });
  if (note) fireEvent.change(field, { target: { value: note } });
  fireEvent.keyDown(field, { key: "Enter" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
}

const pill = () => screen.queryByRole("button", { name: "Reply" });
const badges = () =>
  screen.queryAllByRole("button", { name: /^Change reply/ }).map((badge) => badge.dataset.number);
const send = () => screen.getByRole<HTMLButtonElement>("button", { name: "Send" });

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
    new DOMRect(0, 0, 900, 700),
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
  return { posted, forms, messages };
}

test("picks words across paragraphs, marks and lists them, and sends them with the typed words", async () => {
  const { posted } = mockChat({ messages: [message(1, "agent", STORED)] });
  render(chat("session-1"));
  const open = (await screen.findByText("Open on the")).firstChild!;
  const then = screen.getByText("Then").firstChild!;
  const pour = screen.getByText("pour", { selector: "strong" }).firstChild!;

  select(open, "Open on ".length, then, "Then".length);
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));
  const popup = screen.getByRole("dialog", { name: "Reply" });
  expect(within(popup).getByText("the handle. Then")).toBeTruthy();
  const note = within(popup).getByRole("textbox", { name: "Note" });
  expect(note.getAttribute("placeholder")).toBe("Add a note (optional)");
  expect(document.activeElement).toBe(note);
  fireEvent.change(note, { target: { value: "Show the handle close." } });
  fireEvent.keyDown(note, { key: "Enter" });

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(badges()).toEqual(["1"]);
  const marked = () =>
    [...document.querySelectorAll(".prose .passage-mark")].map((mark) => mark.textContent);
  expect(marked()).toEqual(["the ", "handle", ".", "Then"]);

  // A second pick may hold words of the first. Marked words are drawn afresh.
  const markedThen = screen.getByText("Then", { selector: "mark span" }).firstChild!;
  select(markedThen, 0, pour, "pour".length);
  await reply();
  expect(badges()).toEqual(["1", "2"]);
  expect(marked()).toEqual(["the ", "handle", ".", "Then", " ", "pour"]);

  const chip = screen.getByRole("button", { name: "2 replies" });
  await userEvent.click(chip);
  const list = screen.getByRole("list", { name: "2 replies" });
  const rows = within(list).getAllByRole("listitem");
  expect(rows.map((row) => row.textContent)).toEqual([
    "1the handle. ThenShow the handle close.",
    "2Then pour",
  ]);
  await userEvent.type(screen.getByRole("textbox", { name: "Message" }), "Keep it simple.");
  await userEvent.click(send());

  expect(posted).toEqual([
    {
      text: "Keep it simple.",
      passages: [
        { message: 1, text: "the *handle*.\n\nThen", comment: "Show the handle close." },
        { message: 1, text: "Then **pour", comment: "" },
      ],
    },
  ]);
  const sent = (await screen.findByText("Show the handle close.")).closest("li")!;
  expect(
    within(sent)
      .getAllByRole("blockquote")
      .map((quote) => quote.textContent),
  ).toEqual(["the handle.\nThen", "Then pour"]);
  expect(sent.querySelectorAll(".passage-sent p")).toHaveLength(1);
  expect(within(sent).getByText("Keep it simple.")).toBeTruthy();
  expect(within(sent).queryByText("All owner words as one string")).toBeNull();
  expect(within(sent).getByRole("button", { name: "Remove waiting message" })).toBeTruthy();
  expect(within(sent).queryByRole("button", { name: "Edit waiting message" })).toBeNull();
  await waitFor(() => expect(badges()).toEqual([]));
  expect(marked()).toEqual([]);
  expect(screen.queryByRole("button", { name: /repl(y|ies)$/ })).toBeNull();
  expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Message" }).value).toBe("");
});

test("a badge opens its note to change or remove it, and the others are numbered again", async () => {
  mockChat();
  render(chat("session-1"));
  const source = (await screen.findByText(/For the opening/)).closest<HTMLElement>(".prose")!;
  selectWords(source, PASSAGE);
  await reply("Use the blue one.");
  selectWords(source, "Then pour the coffee.");
  await reply("Pour slowly.");

  const first = screen.getByRole("button", { name: "Change reply 1" });
  first.focus();
  await userEvent.click(first);
  let popup = screen.getByRole("dialog", { name: "Change reply" });
  const note = within(popup).getByRole<HTMLInputElement>("textbox", { name: "Note" });
  expect(note.value).toBe("Use the blue one.");
  expect(document.activeElement).toBe(note);
  fireEvent.change(note, { target: { value: "Use the green one." } });
  fireEvent.keyDown(note, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  await waitFor(() => expect(document.activeElement).toBe(first));

  await userEvent.click(first);
  popup = screen.getByRole("dialog", { name: "Change reply" });
  expect(within(popup).getByRole<HTMLInputElement>("textbox").value).toBe("Use the blue one.");
  fireEvent.change(within(popup).getByRole("textbox"), { target: { value: "Green." } });
  await userEvent.click(within(popup).getByRole("button", { name: "Save" }));
  await userEvent.click(screen.getByRole("button", { name: "2 replies" }));
  expect(screen.getByText("Green.")).toBeTruthy();

  await userEvent.click(first);
  await userEvent.click(screen.getByRole("button", { name: "Remove" }));
  expect(badges()).toEqual(["1"]);
  expect(screen.getByRole("list", { name: "1 reply" }).textContent).toBe(
    "1Then pour the coffee.Pour slowly.",
  );
  await userEvent.click(screen.getByRole("button", { name: "Remove reply 1" }));
  expect(badges()).toEqual([]);
  expect(screen.queryByRole("button", { name: "1 reply" })).toBeNull();
});

test("the marks stay on their words when new messages arrive", async () => {
  const { messages } = mockChat();
  render(chat("session-1"));
  const source = (await screen.findByText(/For the opening/)).closest<HTMLElement>(".prose")!;
  selectWords(source, "Then pour the coffee.");
  await reply("Slower.");
  messages.push(message(2, "agent", "Then pour the coffee, said again."));

  await screen.findByText("Then pour the coffee, said again.", {}, { timeout: 4000 });
  const marks = [...document.querySelectorAll(".passage-mark")];
  expect(marks.map((mark) => mark.textContent)).toEqual(["Then pour the coffee."]);
  expect(marks[0].closest("[data-passage-message]")?.getAttribute("data-passage-message")).toBe(
    "1",
  );
  expect(badges()).toEqual(["1"]);
});

test("selections inside and across bold words quote the same part of the stored message", async () => {
  const { posted } = mockChat({
    messages: [message(1, "agent", "Open with the **blue mug** next and finish.")],
  });
  render(chat("session-1"));
  await screen.findByText("blue mug");
  const before = screen.getByText("Open with the").firstChild!;
  const after = screen.getByText("next and finish.").firstChild!;

  select(before, "Open with ".length, after, " next".length);
  await reply("Make this the opening.");
  const mug = screen.getByText("blue mug", { selector: "mark strong" }).firstChild!;
  select(mug, "blue ".length, mug, "blue mug".length);
  await reply("Use ours.");
  await userEvent.click(send());

  expect(posted).toEqual([
    {
      text: "",
      passages: [
        { message: 1, text: "the **blue mug** next", comment: "Make this the opening." },
        { message: 1, text: "mug", comment: "Use ours." },
      ],
    },
  ]);
});

test("selections in list items and across table cells quote the stored words", async () => {
  const { posted } = mockChat({ messages: [message(1, "agent", STORED)] });
  render(chat("session-1"));
  const item = (await screen.findByText("rising", { selector: "li > span" })).firstChild!;
  const cell = screen.getByText("The pour").firstChild!;
  const rising = screen.getByText("rising", { selector: "em" }).firstChild!;

  select(item, " r".length, item, " rising".length);
  await reply("Note 1");
  select(cell, "The ".length, rising, "rising".length);
  await userEvent.click(screen.getByRole("button", { name: "Reply" }));
  expect(within(screen.getByRole("dialog")).getByText("pour Steam rising")).toBeTruthy();
  fireEvent.keyDown(screen.getByRole("textbox", { name: "Note" }), { key: "Enter" });
  await userEvent.click(screen.getByRole("button", { name: "2 replies" }));
  expect(screen.getByRole("list", { name: "2 replies" }).textContent).toBe(
    "1isingNote 12pour Steam rising",
  );
  await userEvent.click(send());

  expect(posted[0].passages.map(({ text }) => text)).toEqual(["ising", "pour | Steam *rising"]);
  const sent = (await screen.findByText("Note 1")).closest("li")!;
  expect(
    within(sent)
      .getAllByRole("blockquote")
      .map((quote) => quote.textContent),
  ).toEqual(["ising", "pour Steam rising"]);
});

test("a reply without a note needs typed words or a file before it can be sent", async () => {
  const { posted, forms } = mockChat();
  render(chat("session-1"));
  selectWords(await screen.findByText(/For the opening/), PASSAGE);
  await reply();
  expect(send().disabled).toBe(true);
  const box = screen.getByRole("textbox", { name: "Message" });
  fireEvent.change(box, { target: { value: "  " } });
  expect(send().disabled).toBe(true);
  const file = new File(["photo"], "mug.png", { type: "image/png" });
  await userEvent.upload(screen.getByLabelText("Photos"), file);
  expect(send().disabled).toBe(false);
  await userEvent.click(screen.getByRole("button", { name: "Remove mug.png" }));
  expect(send().disabled).toBe(true);
  fireEvent.change(box, { target: { value: "Show it." } });
  expect(send().disabled).toBe(false);
  await userEvent.click(send());
  expect(posted).toEqual([
    { text: "Show it.", passages: [{ message: 1, text: PASSAGE, comment: "" }] },
  ]);
  expect(forms).toHaveLength(0);
});

test("replies to texts of the Ideas card, which carry marks too", async () => {
  const opening = "My advice:\n- **Which mug.** The tall one, for its handle.";
  const { posted, forms } = mockChat({
    messages: [
      message(1, "agent", SOURCE),
      { ...message(2, "agent", ""), plan_card: { ...CARD, opening } },
    ],
  });
  render(chat("session-1"));
  await screen.findByText(/For the opening/);
  const card = screen.getByRole("form", { name: "Ideas card" });
  selectWords(screen.getByText(/The tall one/), "The tall one");
  await reply("Yes, the tall one.");

  const row = within(card).getByRole("button", { name: "The morning pour", pressed: true });
  selectWords(within(row).getByText(CARD.pick_why!), "easy to show");
  fireEvent.click(row, { detail: 1 });
  expect(row.getAttribute("aria-pressed")).toBe("true");
  await reply("Show it.");
  expect(within(row).getByText("easy to show", { selector: "mark span" })).toBeTruthy();
  // On a row, which is a button itself, the badge opens its note without ticking the row.
  const rowBadge = row.querySelector<HTMLElement>(".passage-badge")!;
  expect(rowBadge.dataset.number).toBe("2");
  fireEvent.click(rowBadge);
  expect(row.getAttribute("aria-pressed")).toBe("true");
  expect(within(screen.getByRole("dialog")).getByRole<HTMLInputElement>("textbox").value).toBe(
    "Show it.",
  );
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

  selectWords(within(card).getByText("Product demo"), "Product demo");
  await reply("Keep this format.");
  const file = new File(["photo"], "mug.png", { type: "image/png" });
  await userEvent.upload(screen.getByLabelText("Photos"), file);
  await userEvent.click(send());
  expect(posted).toEqual([
    {
      text: "",
      passages: [
        { message: 2, text: "The tall one", comment: "Yes, the tall one." },
        { message: 2, text: "easy to show", comment: "Show it." },
        { message: 2, text: "Product demo", comment: "Keep this format." },
      ],
    },
  ]);
  expect(forms[0].get("photos")).toBe(file);
});

test("a reply to one idea's words marks only that idea, not another with the same words", async () => {
  const [idea] = CARD.questions[0].choices as CardPlan[];
  const questions: PlanCard["questions"] = [
    {
      key: "plan",
      asks: "Which idea?",
      pick: 0,
      choices: [idea, { ...idea, title: "The evening pour" }],
    },
  ];
  const { posted } = mockChat({
    messages: [{ ...message(1, "agent", ""), plan_card: { ...CARD, questions } }],
  });
  render(chat("session-1"));
  const card = await screen.findByRole("form", { name: "Ideas card" });
  selectWords(within(card).getAllByText("Product demo")[1], "Product demo");
  await reply("This format.");

  const kinds = [...card.querySelectorAll('[data-passage-text="Product demo"]')];
  expect(kinds.map((kind) => kind.querySelector("mark") !== null)).toEqual([false, true]);
  expect(card.querySelectorAll(".passage-badge")).toHaveLength(1);
  await userEvent.click(send());
  expect(posted[0].passages).toEqual([
    { message: 1, text: "Product demo", comment: "This format." },
  ]);
});

test("offers nothing for notices, owner words, crossed texts and selections over the limit", async () => {
  const long = "a".repeat(2001);
  mockChat({
    messages: [
      message(1, "agent", SOURCE),
      message(2, "notice", "Reading the page"),
      message(3, "user", "Make it slow"),
      { ...message(4, "agent", long), plan_card: CARD },
      message(5, "agent", "Another message."),
    ],
  });
  render(chat("session-1"));
  const source = await screen.findByText(/For the opening/);
  selectWords(source, PASSAGE);
  expect(pill()).toBeTruthy();
  document.getSelection()!.removeAllRanges();
  fireEvent(document, new Event("selectionchange"));
  expect(pill()).toBeNull();

  for (const words of ["Reading the page", "Make it slow", long]) {
    selectWords(screen.getByText(words), words);
    expect(pill()).toBeNull();
  }
  const open = screen.getByText("Start on the ceramic handle.").firstChild as Text;
  const why = screen.getByText(CARD.pick_why!).firstChild as Text;
  select(open, 2, why, 5);
  expect(pill()).toBeNull();
  const another = screen.getByText("Another message.").firstChild as Text;
  select(source.firstChild!, 2, another, 4);
  expect(pill()).toBeNull();
});

test("the pill sits over the selection, inside the window, and goes when the chat scrolls", async () => {
  mockChat();
  render(chat("session-1"));
  const text = (await screen.findByText(/For the opening/)).firstChild as Text;
  const at = (left: number, top: number, width = 140) => {
    select(text, 0, text, 3, new DOMRect(left, top, width, 20));
    const { style } = pill()!;
    return [parseFloat(style.left), parseFloat(style.top)];
  };
  expect(at(100, 300)).toEqual([100, 300 - 30 - 8]);
  // No room above: under the selection. At the right edge: pulled in.
  expect(at(960, 30)).toEqual([1000 - 80 - 8, 30 + 20 + 8]);
  expect(at(-20, 300, 20)).toEqual([8, 300 - 30 - 8]);
  select(text, 0, text, 3, new DOMRect(100, 20, 140, 690));
  expect(parseFloat(pill()!.style.top)).toBe(700 - 30 - 8);

  fireEvent.scroll(document.querySelector(".thread")!);
  expect(pill()).toBeNull();
});

test("keeps the replies when the server refuses them and starts another session without them", async () => {
  const refusal = "That passage is no longer in the selected message.";
  mockChat({ refusal });
  const { rerender } = render(chat("session-1"));
  selectWords(await screen.findByText(/For the opening/), PASSAGE);
  await reply("Use our blue one.");
  const extra = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Message" });
  fireEvent.change(extra, { target: { value: "One more thing." } });
  await userEvent.click(send());

  expect((await screen.findByRole("alert")).textContent).toBe(refusal);
  expect(extra.value).toBe("One more thing.");
  expect(badges()).toEqual(["1"]);
  expect(screen.getByRole("button", { name: "1 reply" })).toBeTruthy();

  rerender(chat("session-2"));
  await screen.findByText(/For the opening/);
  expect(screen.queryByRole("button", { name: "1 reply" })).toBeNull();
  expect(badges()).toEqual([]);
  expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Message" }).value).toBe("");
});

test("offers no reply after ten replies", async () => {
  mockChat();
  render(chat("session-1"));
  const source = await screen.findByText(/For the opening/);
  const text = source.closest<HTMLElement>("[data-passage-text]")!;
  for (let number = 0; number < 10; number++) {
    selectWords(text, PASSAGE);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Reply" }));
    });
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Note" }), { key: "Enter" });
  }
  expect(screen.getByRole("button", { name: "10 replies" })).toBeTruthy();
  selectWords(text, PASSAGE);
  expect(pill()).toBeNull();
});
