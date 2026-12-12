// Set up for every test file (vite.config.ts, test.setupFiles).
import { vi } from "vitest";

// jsdom reads no video, so a video's length is unread unless a test says otherwise.
vi.mock("./videoLength", () => ({ videoSeconds: vi.fn(async () => null) }));

/** The browser's older request, served by whatever `fetch` the test stubbed, so a message
 * with a video (sent with it for its upload progress) reaches the same fake server. */
class RequestOverFetch {
  upload: { onprogress: ((event: ProgressEvent) => void) | null } = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  ontimeout: (() => void) | null = null;
  status = 0;
  responseText = "";
  private method = "GET";
  private url = "";
  private headers: Record<string, string> = {};
  private answered = new Headers();

  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }

  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }

  getResponseHeader(name: string) {
    return this.answered.get(name);
  }

  send(body: XMLHttpRequestBodyInit | null) {
    void fetch(this.url, { method: this.method, body, headers: this.headers }).then(
      async (response) => {
        this.status = response.status;
        this.answered = response.headers;
        this.responseText = await response.text();
        this.onload?.();
      },
      () => this.onerror?.(),
    );
  }
}

globalThis.XMLHttpRequest = RequestOverFetch as unknown as typeof XMLHttpRequest;
