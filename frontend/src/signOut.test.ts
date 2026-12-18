import { afterEach, expect, it, vi } from "vitest";
import { signOut } from "./api";

const saved = vi.hoisted(() => ({ forgetSavedVideos: vi.fn(async () => undefined) }));
vi.mock("./savedVideos", () => saved);

afterEach(() => {
  vi.unstubAllGlobals();
});

it("deletes the browser's saved videos on sign-out", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
  await signOut();
  expect(saved.forgetSavedVideos).toHaveBeenCalledTimes(1);
});
