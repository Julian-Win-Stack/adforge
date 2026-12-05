import { afterEach, expect, test, vi } from "vitest";
import { apiFetch, onSignedOut } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

test("a 401 from any call, a photo fetched back included, says the person is signed out", async () => {
  vi.stubGlobal("fetch", async () => new Response(null, { status: 401 }));
  const heard = vi.fn();
  const stop = onSignedOut(heard);

  await apiFetch("/media/uploads/pearl-studs.jpg");
  stop();
  await apiFetch("/media/uploads/pearl-studs.jpg");

  expect(heard).toHaveBeenCalledTimes(1);
});
