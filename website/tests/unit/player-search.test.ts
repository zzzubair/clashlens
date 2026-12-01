import { afterEach, describe, expect, it, vi } from "vitest";

import {
  loadPlayerSuggestions,
  type PlayerSearchLoaderData,
} from "../../app/lib/player-search-data";
import { suggestionMatches } from "../../app/ui/suggest";
import { possiblePlayerTag, searchedPlayerTag } from "../../app/lib/player-tag";
import { loader as searchLoader } from "../../app/pages/data/search.server";

const answer = (query: string, failed = false): PlayerSearchLoaderData => ({
  query,
  search: failed ? null : ({ query, results: [], users: [], exactTag: null } as never),
  error: failed ? { error: { code: "unavailable", message: "Down." } } : null,
});

const tagRows = (query: string, data: PlayerSearchLoaderData | null) =>
  suggestionMatches(data, query, null)
    .filter((m) => m.key === "tag")
    .map((m) => m.href);

describe("bare player tags", () => {
  it("opens only a #tag, and offers text without the # as a possible tag", () => {
    expect(searchedPlayerTag(" #2py0lq ")).toBe("#2PY0LQ");
    expect(searchedPlayerTag("#curry")).toBe("#CURRY");
    expect(searchedPlayerTag("2py0lq")).toBeNull();
    expect(searchedPlayerTag("Curry2")).toBeNull();
    expect(searchedPlayerTag("#2PY0LA")).toBeNull();
    expect(possiblePlayerTag(" 2py0lq ")).toBe("#2PY0LQ");
    expect(possiblePlayerTag("Curry2")).toBe("#CURRY2");
    expect(possiblePlayerTag("YQQ")).toBe("#YQQ");
    expect(possiblePlayerTag("Ali 2")).toBeNull();
  });

  it("opens the player page when the search page gets a #tag", async () => {
    const response = await searchLoader({
      request: new Request("https://clashlens.example/search?q=%232py0lq"),
    } as never).catch((thrown: unknown) => thrown);
    expect(response).toBeInstanceOf(Response);
    expect((response as Response).headers.get("Location")).toBe("/players/%232PY0LQ");
  });

  it("still offers the typed tag when the name search fails", () => {
    expect(tagRows("curry2", answer("curry2", true))).toEqual(["/players/%23CURRY2"]);
  });

  it("offers a short bare tag as a suggestion", () => {
    expect(tagRows("lq2", answer("lq2"))).toEqual(["/players/%23LQ2"]);
  });

  it("offers a letter-only tag as a choice beside name results", () => {
    expect(tagRows("yqq", answer("yqq"))).toEqual(["/players/%23YQQ"]);
    expect(tagRows("ali", answer("ali"))).toEqual([]);
  });
});

describe("suggestion requests", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  const stalledReply = () =>
    vi.fn((_url: string, init: RequestInit) =>
      Promise.resolve({
        json: () =>
          new Promise((_resolve, reject) =>
            init.signal?.addEventListener("abort", () => reject(new Error("aborted"))),
          ),
      }),
    );

  it("answers Search unavailable when the reply stalls past the deadline", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", stalledReply());
    const pending = loadPlayerSuggestions("ali", new AbortController().signal, 1_000);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(await pending).toEqual({
      query: "ali",
      search: null,
      error: { error: { code: "unavailable", message: "Search did not answer." } },
    });
  });

  it("answers nothing once cancelled, and stops the download", async () => {
    const fetch = stalledReply();
    vi.stubGlobal("fetch", fetch);
    const controller = new AbortController();
    const pending = loadPlayerSuggestions("ali", controller.signal);
    await Promise.resolve();
    controller.abort();
    expect(await pending).toBeNull();
    expect(fetch.mock.calls[0][1].signal?.aborted).toBe(true);
  });

  const reply = (body: unknown) =>
    vi.fn(() => Promise.resolve({ json: () => Promise.resolve(body) }));

  it("answers Search unavailable for a JSON error that is not a search reply", async () => {
    vi.stubGlobal("fetch", reply({ error: "upstream unavailable" }));
    expect(await loadPlayerSuggestions("ali", new AbortController().signal)).toEqual({
      query: "ali",
      search: null,
      error: { error: { code: "unavailable", message: "Search did not answer." } },
    });
  });

  it("keeps the search endpoint's own answers and refusals", async () => {
    const refused = {
      query: "ali",
      search: null,
      error: {
        error: { code: "rate_limited", message: "Slow down.", retryAfterSeconds: 9 },
      },
    };
    for (const body of [answer("ali"), refused]) {
      vi.stubGlobal("fetch", reply(body));
      expect(await loadPlayerSuggestions("ali", new AbortController().signal)).toEqual(
        body,
      );
    }
  });
});
