import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { onCallFailed, sendMessage, UploadStopped } from "./api";

// A video upload goes by the browser's older request, not fetch: its failures are reported
// to the page's record of failed calls all the same (spec #1766).

let requests: FakeRequest[];

/** The browser's upload request, held so a test says how it ends. */
class FakeRequest {
  upload = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  ontimeout: (() => void) | null = null;
  status = 0;
  responseText = "";

  constructor() {
    requests.push(this);
  }
  open() {}
  setRequestHeader() {}
  getResponseHeader(name: string) {
    return name.toLowerCase() === "content-type" ? "application/json" : null;
  }
  send() {}
}

let failed: { method: string; url: string; status: number | null }[];
let stopListening: () => void;

beforeEach(() => {
  requests = [];
  failed = [];
  vi.stubGlobal("XMLHttpRequest", FakeRequest);
  stopListening = onCallFailed((method, url, response) =>
    failed.push({ method, url, status: response?.status ?? null }),
  );
});

afterEach(() => {
  stopListening();
  vi.unstubAllGlobals();
});

function sendVideo() {
  const video = new File(["v"], "clip.mp4", { type: "video/mp4" });
  return sendMessage("s1", "here", [video], { onUpload: () => {} });
}

test("an upload that stops before an answer is reported as a failed call with no answer", async () => {
  const sending = sendVideo();
  await vi.waitFor(() => expect(requests).toHaveLength(1));

  requests[0].onerror?.();

  await expect(sending).rejects.toBeInstanceOf(UploadStopped);
  expect(failed).toEqual([{ method: "POST", url: "/api/sessions/s1/messages/", status: null }]);
});

test("an upload the server refuses is reported as a failed call with its answer", async () => {
  const sending = sendVideo();
  await vi.waitFor(() => expect(requests).toHaveLength(1));

  requests[0].status = 413;
  requests[0].responseText = JSON.stringify({ detail: "Too big." });
  requests[0].onload?.();

  await expect(sending).rejects.toThrow();
  expect(failed).toEqual([{ method: "POST", url: "/api/sessions/s1/messages/", status: 413 }]);
});
