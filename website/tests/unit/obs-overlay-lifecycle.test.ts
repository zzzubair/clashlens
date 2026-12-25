import { afterEach, beforeEach, expect, it, vi } from "vitest";
import DOMAIN from "../../../testdata/w6-domain-contract.json";
import { mountOverlay } from "../../app/lib/obs-overlay-view";

const ORIGIN = "https://clashlens.example";
let stop: (() => void) | undefined;
let message: (event: { origin: string; data: unknown }) => void;
const elements = () => ({
  innerHTML: "",
  style: {},
  firstElementChild: { offsetWidth: 366, offsetHeight: 222, style: {} },
  querySelector: () => null,
});
let stage: ReturnType<typeof elements>;
const fetchMock = vi.fn();

beforeEach(() => {
  vi.useFakeTimers();
  fetchMock.mockReset();
  stage = elements();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("location", { origin: ORIGIN });
  vi.stubGlobal("document", {
    fonts: { ready: Promise.resolve(), load: () => Promise.resolve() },
  });
  vi.stubGlobal("window", {
    parent: { postMessage: vi.fn() },
    addEventListener: (_type: string, listener: typeof message) => {
      message = listener;
    },
    removeEventListener: vi.fn(),
  });
});

afterEach(() => {
  stop?.();
  stop = undefined;
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function mount(link: string | null) {
  const root = { innerHTML: "", querySelector: () => stage } as unknown as HTMLElement;
  stop = mountOverlay(root, { link, search: "?p=2PP&w=366&h=222" });
}

it.each([false, true])(
  "starts a preview on its first settings message, demo=%s",
  async (demo) => {
    fetchMock.mockResolvedValue(
      Response.json({ state: "legend", name: "Nova", trophies: 5300 }),
    );
    mount(null);
    expect(fetchMock).not.toHaveBeenCalled();
    message({
      origin: ORIGIN,
      data: {
        type: "cl-overlay-settings",
        contract: DOMAIN.overlay,
        search: `?p=2PP&w=366&h=222${demo ? "&demo=1" : ""}`,
      },
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(stage.innerHTML).toContain("Nova");
    await vi.advanceTimersByTimeAsync(demo ? 800 : 20_000);
    if (demo) expect(stage.innerHTML).toContain("Net today");
    expect(fetchMock).toHaveBeenCalledTimes(demo ? 1 : 2);
  },
);

it("keeps a retired link blank and stops polling after a late player reply", async () => {
  let finish!: (reply: Response) => void;
  fetchMock.mockImplementation(async (url: string) => {
    if (url.startsWith("/resources/"))
      return new Promise<Response>((resolve) => {
        finish = resolve;
      });
    return fetchMock.mock.calls.length === 1
      ? Response.json({
          version: 1,
          tag: "#2PP",
          settings: { w: "366", h: "222" },
          settingsContract: DOMAIN.overlay,
        })
      : new Response(null, { status: 404 });
  });
  mount("saved-link");
  await vi.advanceTimersByTimeAsync(0);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(3_000);
  finish(Response.json({ state: "legend", name: "Late player" }));
  await vi.advanceTimersByTimeAsync(0);
  expect(stage.innerHTML).toBe("");
  await vi.advanceTimersByTimeAsync(59_999);
  expect(fetchMock).toHaveBeenCalledTimes(3);
  await vi.advanceTimersByTimeAsync(1);
  expect(fetchMock).toHaveBeenCalledTimes(4);
});

function stalledBody(signal: AbortSignal, status = 200) {
  return new Response(
    new ReadableStream({
      start(controller) {
        signal.addEventListener("abort", () =>
          controller.error(new DOMException("aborted", "AbortError")),
        );
      },
    }),
    { status },
  );
}

it("clears a retired link at once when its 404 body stalls", async () => {
  fetchMock.mockImplementation(async (url: string, init: RequestInit) => {
    if (url.startsWith("/resources/"))
      return Response.json({ state: "legend", name: "Nova", trophies: 5300 });
    return fetchMock.mock.calls.length === 1
      ? Response.json({
          version: 1,
          tag: "#2PP",
          settings: { w: "366", h: "222" },
          settingsContract: DOMAIN.overlay,
        })
      : stalledBody(init.signal!, 404);
  });
  mount("saved-link");
  await vi.advanceTimersByTimeAsync(0);
  expect(stage.innerHTML).toContain("Nova");
  await vi.advanceTimersByTimeAsync(3_000);
  expect(fetchMock).toHaveBeenCalledTimes(3);
  expect(stage.innerHTML).toBe("");
  expect((fetchMock.mock.calls[2][1] as RequestInit).signal!.aborted).toBe(true);
  await vi.advanceTimersByTimeAsync(59_999);
  expect(fetchMock).toHaveBeenCalledTimes(3);
});

it("times out a player reply that stalls after its headers and keeps polling", async () => {
  fetchMock.mockImplementation(async (_url: string, init: RequestInit) =>
    stalledBody(init.signal!),
  );
  mount(null);
  message({
    origin: ORIGIN,
    data: { type: "cl-overlay-settings", contract: DOMAIN.overlay, search: "?p=2PP" },
  });
  await vi.advanceTimersByTimeAsync(0);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(12_000);
  expect((fetchMock.mock.calls[0][1] as RequestInit).signal!.aborted).toBe(true);
  await vi.advanceTimersByTimeAsync(20_000);
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it("times out stalled link settings, follows again, and aborts the read on teardown", async () => {
  fetchMock.mockImplementation(async (_url: string, init: RequestInit) =>
    stalledBody(init.signal!),
  );
  mount("saved-link");
  await vi.advanceTimersByTimeAsync(0);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(12_000 + 3_000);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  const second = (fetchMock.mock.calls[1][1] as RequestInit).signal!;
  expect(second.aborted).toBe(false);
  stop?.();
  stop = undefined;
  expect(second.aborted).toBe(true);
  await vi.advanceTimersByTimeAsync(60_000);
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it("schedules nothing when a demo's player read is aborted by teardown", async () => {
  fetchMock.mockImplementation(
    (_url: string, init: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        init.signal!.addEventListener("abort", () => reject(init.signal!.reason));
      }),
  );
  mount(null);
  message({
    origin: ORIGIN,
    data: {
      type: "cl-overlay-settings",
      contract: DOMAIN.overlay,
      search: "?p=2PP&w=366&h=222&demo=1",
    },
  });
  await vi.advanceTimersByTimeAsync(0);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  const before = stage.innerHTML;
  stop?.();
  stop = undefined;
  await vi.advanceTimersByTimeAsync(0);
  expect(vi.getTimerCount()).toBe(0);
  expect(stage.innerHTML).toBe(before);
});

it("sends If-None-Match and include_contract=0 on overlay polls and handles 304 without resetting", async () => {
  let settingsCalls = 0;
  let playerCalls = 0;
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const headers = new Headers(init?.headers);
    if (url.startsWith("/o/")) {
      settingsCalls += 1;
      if (settingsCalls === 1) {
        expect(url).toBe("/o/saved-link/settings");
        expect(headers.get("if-none-match")).toBeNull();
        return Response.json(
          {
            version: 1,
            tag: "#2PP",
            settings: { w: "366", h: "222" },
            settingsContract: DOMAIN.overlay,
          },
          { headers: { ETag: 'W/"v1-2PP"' } },
        );
      }
      expect(url).toBe("/o/saved-link/settings?include_contract=0");
      if (settingsCalls === 2) {
        expect(headers.get("if-none-match")).toBe('W/"v1-2PP"');
        return new Response(null, { status: 304, headers: { ETag: 'W/"v1-2PP"' } });
      }
      expect(headers.get("if-none-match")).toBe('W/"v1-2PP"');
      return Response.json(
        { version: 2, tag: "#2PP", settings: { w: "583", h: "146" } },
        { headers: { ETag: 'W/"v2-2PP"' } },
      );
    }
    playerCalls += 1;
    if (playerCalls === 1) {
      expect(headers.get("if-none-match")).toBeNull();
      return Response.json(
        { state: "legend", name: "Nova", trophies: 5300 },
        { headers: { ETag: 'W/"p1"' } },
      );
    }
    expect(headers.get("if-none-match")).toBe('W/"p1"');
    return new Response(null, { status: 304, headers: { ETag: 'W/"p1"' } });
  });

  mount("saved-link");
  await vi.advanceTimersByTimeAsync(0);
  expect(stage.innerHTML).toContain("Nova");

  await vi.advanceTimersByTimeAsync(3_000);
  expect(settingsCalls).toBe(2);
  expect(playerCalls).toBe(1);
  expect(stage.innerHTML).toContain("Nova");

  await vi.advanceTimersByTimeAsync(3_000);
  expect(settingsCalls).toBe(3);

  await vi.advanceTimersByTimeAsync(14_000);
  expect(playerCalls).toBe(2);
  expect(stage.innerHTML).toContain("Nova");
});
