import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { suggestedEmail } from "./emailTypo";
import { PRODUCT_POLL_MS } from "./StartPage";

/** The addresses the screen recording was started at. */
const keptFrom: string[] = [];
vi.mock("./screenKeeper", () => ({
  keepScreen: () => {
    keptFrom.push(window.location.pathname);
    return () => undefined;
  },
}));

const BRACELET = {
  search: "found",
  page: "https://copperline.example/products/copper-chain-bracelet",
  name: "Copper Chain Bracelet",
  photo: "https://cdn.copperline.example/bracelet.jpg",
};
const CUFF = {
  search: "found",
  page: "https://copperline.example/products/copper-cuff",
  name: "Copper Cuff",
  photo: "https://cdn.copperline.example/cuff.jpg",
};
const NO_PRODUCT = { page: "", name: "", photo: "" };
const ACCOUNT = { email: "hello@copperline.example", is_staff: false };

type Answer = { status?: number; body: unknown };

/** The server behind `/start/token-1`: nobody is signed in unless `signedIn` is, and each call to the shop's link
 * gets the answer named for it. */
function fakeBackend(answers: Record<string, Answer>, signedIn: unknown = null) {
  const calls: { what: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", async (input: string, init?: RequestInit) => {
    const path = String(input).split("?")[0];
    const ours = path.match(/^\/api\/shop-links\/token-1\/(\w*)\/?$/);
    if (ours) {
      const what = ours[1] || "read";
      calls.push({ what, body: init?.body ? JSON.parse(init.body as string) : null });
      const { status, body } = answers[what];
      return Response.json(body, { status: status ?? 200 });
    }
    if (path === "/api/auth/me/")
      return signedIn ? Response.json(signedIn) : Response.json({}, { status: 401 });
    if (path === "/api/sessions/") {
      return Response.json([{ id: "chat-1", name: "Copper Chain Bracelet", created_at: "" }]);
    }
    if (path === "/api/folders/") return Response.json([]);
    if (path === "/api/sessions/chat-1/messages/") {
      calls.push({ what: "chat read", body: null });
      return Response.json([], { headers: { "X-Session-Name": "Copper%20Chain%20Bracelet" } });
    }
    return Response.json([]);
  });
  return { calls, sent: (what: string) => calls.filter((one) => one.what === what) };
}

function page(product: unknown): Answer {
  return {
    body: { state: "ready", shop: "Copperline", email: "hello@copperline.example", product },
  };
}

const button = () => screen.getByRole<HTMLButtonElement>("button", { name: "Make my ad" });

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  localStorage.clear();
  document.cookie = "csrftoken=from-cookie; path=/";
  window.history.replaceState(null, "", "/start/token-1");
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const setup = () => userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

test("one press on Make my ad lands in the chat it started", async () => {
  const backend = fakeBackend({
    open: page(BRACELET),
    start: { body: { state: "in", account: ACCOUNT, session: "chat-1" } },
  });
  const user = setup();
  render(<App />);

  await screen.findByRole("heading", { name: "Make a free video ad for Copperline" });
  expect(screen.getByText("Copper Chain Bracelet")).toBeTruthy();
  expect(screen.getByText("copperline.example/products/copper-chain-bracelet")).toBeTruthy();
  await user.click(button());

  await waitFor(() => expect(backend.sent("chat read").length).toBeGreaterThan(0));
  expect(window.location.pathname).toBe("/");
  expect(backend.sent("start")[0].body).toEqual({
    product_page: BRACELET.page,
    email: "hello@copperline.example",
    other_email: "",
    viewer: expect.stringMatching(/^[A-Za-z0-9-]+$/),
  });
});

test("a link already started signs the browser in and opens the chat, with nothing asked", async () => {
  const backend = fakeBackend({
    open: { body: { state: "in", account: ACCOUNT, session: "chat-1" } },
  });
  render(<App />);
  await waitFor(() => expect(backend.sent("chat read").length).toBeGreaterThan(0));
  expect(backend.sent("open")).toHaveLength(1);
});

test("Finding your product turns into the product by itself", async () => {
  const answers = {
    open: page({ ...NO_PRODUCT, search: "looking" }),
    read: page({ ...NO_PRODUCT, search: "looking" }),
  };
  fakeBackend(answers);
  render(<App />);
  await screen.findByText("Finding your product…");
  expect(button().disabled).toBe(true);

  answers.read = page(BRACELET);
  await act(() => vi.advanceTimersByTimeAsync(PRODUCT_POLL_MS));
  expect(await screen.findByText("Copper Chain Bracelet")).toBeTruthy();
  expect(button().disabled).toBe(false);
});

test("with no product found it asks which one, and the button waits for it", async () => {
  const backend = fakeBackend({
    open: page({ ...NO_PRODUCT, search: "not_found" }),
    product: page(CUFF),
  });
  const user = setup();
  render(<App />);
  const box = await screen.findByLabelText("Which product do you want an ad for?");
  expect(button().disabled).toBe(true);

  await user.type(box, "copperline.example/products/copper-cuff");
  expect(await screen.findByText("Copper Cuff")).toBeTruthy();
  expect(screen.getByText("Found. This is the one the ad will be about.")).toBeTruthy();
  expect(button().disabled).toBe(false);
  expect(backend.sent("product").map((one) => one.body)).toEqual([
    { page: "copperline.example/products/copper-cuff" },
  ]);
});

test("a pasted link that won't open says so, and emptying the box keeps the first product", async () => {
  fakeBackend({
    open: page(BRACELET),
    product: { status: 409, body: { code: "no_page", detail: "We couldn't open that page." } },
  });
  const user = setup();
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "Change product" }));
  const box = screen.getByLabelText("Product");
  await user.type(box, "nothing");
  expect(await screen.findByText("We couldn't open that page.")).toBeTruthy();
  expect(button().disabled).toBe(true);

  await user.clear(box);
  expect(screen.getByText("Copper Chain Bracelet")).toBeTruthy();
  expect(button().disabled).toBe(false);
});

test("a mistyped email gets a hint, and both spellings are sent", async () => {
  const backend = fakeBackend({
    open: page(BRACELET),
    start: { body: { state: "in", account: ACCOUNT, session: "chat-1" } },
  });
  const user = setup();
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "Change email" }));
  const box = screen.getByLabelText<HTMLInputElement>("Email to save your ads under");
  await user.clear(box);
  await user.type(box, "sara@gmial.com");
  await user.click(screen.getByRole("button", { name: "sara@gmail.com" }));
  expect(box.value).toBe("sara@gmail.com");
  expect(screen.queryByText(/Did you mean/)).toBeNull();
  await user.click(button());
  await waitFor(() =>
    expect(backend.sent("start")[0]?.body).toEqual({
      product_page: BRACELET.page,
      email: "sara@gmail.com",
      other_email: "sara@gmial.com",
      viewer: expect.any(String),
    }),
  );
});

test("an email with another account offers the sign-in page", async () => {
  fakeBackend({
    open: page(BRACELET),
    start: { status: 409, body: { code: "email_taken", detail: "Taken." } },
  });
  const user = setup();
  render(<App />);
  await screen.findByText("Copper Chain Bracelet");
  await user.click(button());
  expect((await screen.findByRole("alert")).textContent).toBe(
    "hello@copperline.example already has an AdForge account. Sign in or use another email.",
  );
  expect(screen.getByRole("link", { name: "Sign in" }).getAttribute("href")).toBe("/");
  expect(button().disabled).toBe(false);
});

test("a product changed under the page is shown before the ad can start", async () => {
  const backend = fakeBackend({
    open: page(BRACELET),
    start: { status: 409, body: { code: "product_changed", detail: "The product changed." } },
    read: page(CUFF),
  });
  const user = setup();
  render(<App />);
  await screen.findByText("Copper Chain Bracelet");
  await user.click(button());
  expect((await screen.findByRole("alert")).textContent).toBe("The product changed.");
  expect(await screen.findByText("Copper Cuff")).toBeTruthy();
  await user.click(button());
  await waitFor(() => expect(backend.sent("start")).toHaveLength(2));
  expect(backend.sent("start")[1].body).toMatchObject({ product_page: CUFF.page });
});

test("an account its email's owner took over offers the sign-in page", async () => {
  fakeBackend({ open: { body: { state: "sign_in", detail: "It has a password now." } } });
  render(<App />);
  expect(await screen.findByText("It has a password now.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Sign in" }).getAttribute("href")).toBe("/");
});

test("a locked link opens once its own email is typed", async () => {
  const answers: Record<string, Answer> = { open: { body: { state: "locked", detail: "" } } };
  const backend = fakeBackend(answers);
  const user = setup();
  render(<App />);
  const box = await screen.findByRole("textbox", { name: "Your email" });
  expect(screen.queryByText(/Copperline/)).toBeNull();

  answers.open = { body: { state: "locked", detail: "This link isn't yours." } };
  await user.type(box, "info@libas.example");
  await user.click(screen.getByRole("button", { name: "Open" }));
  expect((await screen.findByRole("alert")).textContent).toBe("This link isn't yours.");

  answers.open = page(BRACELET);
  await user.clear(box);
  await user.type(box, "hello@copperline.example");
  await user.click(screen.getByRole("button", { name: "Open" }));
  await screen.findByRole("heading", { name: "Make a free video ad for Copperline" });
  expect(backend.sent("open").map((one) => (one.body as { email?: string }).email)).toEqual([
    undefined,
    "info@libas.example",
    "hello@copperline.example",
  ]);
});

test("a switched-off link shows a plain page", async () => {
  fakeBackend({ open: { status: 404, body: {} } });
  render(<App />);
  expect(await screen.findByRole("heading", { name: "This link is off" })).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});

test("the screen is recorded only once the link's secret has left the address", async () => {
  const shop = {
    ...ACCOUNT,
    records_activity: true,
    records_screen: true,
  };
  fakeBackend({ open: { body: { state: "in", account: shop, session: "chat-1" } } }, shop);
  render(<App />);
  await waitFor(() => expect(keptFrom.length).toBeGreaterThan(0));
  expect(keptFrom).toEqual(["/"]);
});

test.each([
  ["sara@gmial.com", "sara@gmail.com"],
  ["sara@gmail.con", "sara@gmail.com"],
  ["sara@gmai.com", "sara@gmail.com"],
  ["sara@hotmaill.com", "sara@hotmail.com"],
  ["sara@Outlok.com", "sara@outlook.com"],
  ["sara@gmail.com", null],
  ["sara@ymail.com", null],
  ["hello@copperline.example", null],
  ["sara", null],
])("the typo hint for %s is %s", (typed, meant) => {
  expect(suggestedEmail(typed)).toBe(meant);
});
