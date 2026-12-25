import { gunzipSync } from "node:zlib";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { startPostHog } from "../../app/lib/posthog";

const TOKEN = `phc_${"A1b2C3d4E5".repeat(4)}`;
const VISITOR = `ph_${TOKEN}_posthog`;
const UUID7 = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const START = Date.parse("2026-12-20T10:00:00.250Z");
const MINUTE = 60_000;

function storage() {
  const kept = new Map<string, string>();
  return {
    kept,
    getItem: (key: string) => kept.get(key) ?? null,
    setItem: (key: string, value: string) => void kept.set(key, value),
    removeItem: (key: string) => void kept.delete(key),
  };
}

let browser = storage();
let sent: Array<Record<string, unknown>> = [];
let request = vi.fn();

function openTab(sessionStorage = storage()) {
  const closing: Array<() => void> = [];
  const tab = {
    localStorage: browser,
    sessionStorage,
    location: { host: "clashlens.app" },
    addEventListener: (_type: string, listener: () => void) => closing.push(listener),
  };
  vi.stubGlobal("window", tab);
  const posthog = startPostHog(TOKEN);
  return {
    sessionStorage,
    posthog,
    count() {
      vi.stubGlobal("window", tab);
      posthog.capture("$pageview", { route: "home", signed_in: false });
      const { distinct_id, $session_id, $window_id } = sent[sent.length - 1];
      return { id: distinct_id, visit: $session_id, tab: $window_id };
    },
    close: () => closing.forEach((listener) => listener()),
  };
}

beforeEach(() => {
  vi.useFakeTimers({ now: START });
  browser = storage();
  sent = [];
  request = vi.fn((_url: string, { body }: { body: Uint8Array }) => {
    const message = JSON.parse(gunzipSync(body).toString("utf8"));
    sent.push(...message.batch.map((event: { properties: object }) => event.properties));
    return Promise.resolve();
  });
  vi.stubGlobal("fetch", request);
  vi.stubGlobal("navigator", { webdriver: false, userAgent: "Mozilla/5.0" });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("a count sent to PostHog", () => {
  it("is one compressed message with these fields and nothing else", () => {
    openTab().count();
    expect(request).toHaveBeenCalledOnce();
    const [url, options] = request.mock.calls[0];
    expect(url).toBe("https://eu.i.posthog.com/e/");
    expect(options).toMatchObject({
      method: "POST",
      headers: { "Content-Type": "text/plain" },
      keepalive: true,
      referrerPolicy: "strict-origin",
    });
    const id = expect.stringMatching(UUID7);
    expect(JSON.parse(gunzipSync(options.body).toString("utf8"))).toEqual({
      api_key: TOKEN,
      batch: [
        {
          uuid: id,
          event: "$pageview",
          properties: {
            token: TOKEN,
            distinct_id: id,
            $device_id: id,
            $session_id: id,
            $window_id: id,
            $lib: "web",
            $lib_version: "1.434.17",
            $insert_id: expect.stringMatching(/^[0-9a-z]{16}$/),
            $time: START / 1000,
            $host: "clashlens.app",
            $process_person_profile: false,
            route: "home",
            signed_in: false,
            $geoip_disable: true,
          },
          timestamp: "2026-12-20T10:00:00.250Z",
        },
      ],
      sent_at: "2026-12-20T10:00:00.250Z",
    });
  });

  it("is dropped for test browsers and past 100 at once", () => {
    const { posthog } = openTab();
    for (let i = 0; i < 150; i++) posthog.capture("ui_error", { kind: "error" });
    expect(request).toHaveBeenCalledTimes(100);
    vi.setSystemTime(START + 1000);
    for (let i = 0; i < 50; i++) posthog.capture("ui_error", { kind: "error" });
    expect(request).toHaveBeenCalledTimes(110);
    vi.setSystemTime(START + MINUTE);
    vi.stubGlobal("navigator", { webdriver: true, userAgent: "Mozilla/5.0" });
    posthog.capture("ui_error", { kind: "error" });
    vi.stubGlobal("navigator", { webdriver: false, userAgent: "HeadlessChrome/140" });
    posthog.capture("ui_error", { kind: "error" });
    expect(request).toHaveBeenCalledTimes(110);
  });
});

describe("whose count it is", () => {
  it("keeps the ID and visit PostHog's own code stored", () => {
    browser.setItem(
      VISITOR,
      JSON.stringify({
        distinct_id: "kept-id",
        $device_id: "kept-id",
        $user_state: "anonymous",
        $sesid: [START - 5 * MINUTE, "kept-visit", START - 60 * MINUTE],
        $client_session_props: { props: { u: "https://clashlens.app/players/%232PP" } },
      }),
    );
    expect(openTab().count()).toMatchObject({ id: "kept-id", visit: "kept-visit" });
    expect(JSON.parse(browser.getItem(VISITOR) ?? "")).toEqual({
      distinct_id: "kept-id",
      $device_id: "kept-id",
      $sesid: [START, "kept-visit", START - 60 * MINUTE],
    });
  });

  it("starts a new visit after 30 quiet minutes or 24 hours, for the same browser", () => {
    const tab = openTab();
    const first = tab.count();
    vi.setSystemTime(START + 30 * MINUTE);
    expect(tab.count()).toEqual(first);
    vi.setSystemTime(START + 60 * MINUTE + 1);
    const second = tab.count();
    expect(second.id).toBe(first.id);
    expect(second.visit).not.toBe(first.visit);
    expect(second.tab).not.toBe(first.tab);
    for (let half = 1; half <= 48; half++) {
      vi.setSystemTime(START + 60 * MINUTE + 1 + half * 30 * MINUTE);
      expect(tab.count().visit).toBe(second.visit);
    }
    vi.setSystemTime(START + 60 * MINUTE + 2 + 24 * 60 * MINUTE);
    const latest = tab.count();
    expect(latest.visit).not.toBe(second.visit);
    expect(latest.id).toBe(first.id);
  });

  it("shares the visit between tabs and tells the tabs apart", () => {
    const one = openTab();
    const first = one.count();
    const reloaded = (one.close(), openTab(one.sessionStorage));
    expect(reloaded.count()).toEqual(first);
    const copied = storage();
    one.sessionStorage.kept.forEach((value, key) => copied.setItem(key, value));
    const duplicate = openTab(copied).count();
    expect(duplicate).toMatchObject({ id: first.id, visit: first.visit });
    expect(duplicate.tab).not.toBe(first.tab);
  });

  it("lets a busy tab keep an idle one's visit, and starts one in each idle tab", () => {
    const busy = openTab();
    const first = busy.count();
    const idle = openTab();
    const quiet = idle.count();
    vi.advanceTimersByTime(25 * MINUTE);
    busy.count();
    vi.advanceTimersByTime(15 * MINUTE);
    expect(idle.count()).toEqual(quiet);
    vi.advanceTimersByTime(40 * MINUTE);
    const [one, two] = [busy.count(), idle.count()];
    expect(new Set([first.visit, one.visit, two.visit]).size).toBe(3);
    expect(two.id).toBe(first.id);
  });

  it("never brings back an ID deleted while this tab was asleep", () => {
    const tab = openTab();
    const first = tab.count();
    browser.kept.clear();
    vi.advanceTimersByTime(70 * MINUTE);
    expect([...browser.kept.keys()]).toEqual([]);
    const second = tab.count();
    expect(second.id).not.toBe(first.id);
    expect(second.visit).not.toBe(first.visit);
    expect(second.tab).not.toBe(first.tab);
    browser.kept.clear();
    const accepted = openTab().count();
    expect(tab.count()).toMatchObject({ id: accepted.id, visit: accepted.visit });
    expect(tab.count().tab).not.toBe(second.tab);
    browser.kept.clear();
    const again = openTab().count();
    vi.advanceTimersByTime(40 * MINUTE);
    expect(tab.count().id).toBe(again.id);
    expect(JSON.parse(browser.getItem(VISITOR) ?? "").distinct_id).toBe(again.id);
  });

  it.each(["text", "0", "{}", '{"distinct_id":"kept-id","$sesid":{}}'])(
    "still counts when what is saved here is broken: %s",
    (broken) => {
      browser.setItem(VISITOR, broken);
      const tab = openTab();
      const first = tab.count();
      expect(first).toMatchObject({ id: expect.any(String), visit: expect.any(String) });
      expect(tab.count()).toEqual(first);
    },
  );

  it("is a new browser after forgetting", () => {
    const tab = openTab();
    const first = tab.count();
    browser.kept.clear();
    tab.sessionStorage.kept.clear();
    tab.posthog.forget();
    const second = tab.count();
    expect(second.id).not.toBe(first.id);
    expect(second.visit).not.toBe(first.visit);
    expect(tab.count()).toEqual(second);
  });

  it("counts one visitor on a page that cannot store anything", () => {
    browser.setItem = () => {
      throw new Error("blocked");
    };
    const tab = openTab();
    expect(tab.count()).toEqual(tab.count());
    vi.advanceTimersByTime(70 * MINUTE);
    expect(browser.kept.size).toBe(0);
    expect(request).toHaveBeenCalledTimes(2);
  });
});
