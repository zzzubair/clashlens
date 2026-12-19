import { createServer } from "node:http";
import { gzipSync } from "node:zlib";
import { beforeEach, expect, it, vi } from "vitest";
import DOMAIN from "../../../testdata/w6-domain-contract.json";
import type { OverlayPlayer } from "../../app/lib/obs-overlay";
import { loader as playerLoader } from "../../app/routes/obs-overlay.player";
import { loader as settingsLoader } from "../../app/routes/obs-overlay.settings";
import { getOverlayPlayer } from "../../app/services/obs-overlay.server";

const mocks = vi.hoisted(() => ({
  requestJsonRaw: vi.fn(),
}));

vi.mock("../../app/services/python-transport.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/python-transport.server")>();
  return {
    ...actual,
    requestJsonRaw: (...args: Parameters<typeof actual.requestJsonRaw>) =>
      mocks.requestJsonRaw(...args),
  };
});

const battle = (id: string, kind: "attack" | "defense", trophies: number) => ({
  id: `${kind}-${id}`,
  kind,
  at: "2026-10-08T06:00:00Z",
  stars: 3,
  destruction: 100,
  trophies,
  opponent: "Rival",
});

function apiOverlayPlayer(
  tag: string,
  battlesComplete: boolean,
  rank: number | null = null,
) {
  return {
    kind: "obs-overlay-player",
    tag,
    state: "legend",
    name: "Nova",
    trophies: 5040,
    profile_read_at: "2026-10-08T12:00:00Z",
    rank,
    day: {
      number: 4,
      of: 28,
      gained: battlesComplete ? 120 : null,
      lost: battlesComplete ? 80 : null,
      net: battlesComplete ? 40 : null,
      battles: [
        battle("a", "attack", 40),
        battle("aa", "attack", 40),
        battle("aaa", "attack", 40),
        battle("d", "defense", -40),
        battle("dd", "defense", -40),
      ],
    },
  };
}

const overlayResponse = async (tag: string, ifNoneMatch?: string) => {
  const request = new Request(
    `https://clashlens.example/resources/players/${encodeURIComponent(tag)}/overlay`,
    ifNoneMatch ? { headers: { "If-None-Match": ifNoneMatch } } : undefined,
  );
  return playerLoader({
    params: { tag },
    request,
  } as Parameters<typeof playerLoader>[0]);
};

const overlayFor = async (tag: string) =>
  (
    (await playerLoader({
      params: { tag },
    } as Parameters<typeof playerLoader>[0])) as unknown as {
      data: OverlayPlayer;
    }
  ).data;

beforeEach(() => {
  vi.resetAllMocks();
});

it("leaves the day's totals unknown while a battle may be missing", async () => {
  mocks.requestJsonRaw.mockResolvedValue({
    status: 200,
    payload: apiOverlayPlayer("#2PY", false),
    etag: null,
  });
  const overlay = await overlayFor("#2PY");
  expect(overlay.day).toMatchObject({ gained: null, lost: null, net: null });
  expect(overlay.day?.battles).toHaveLength(5);
  expect(mocks.requestJsonRaw).toHaveBeenCalledWith("/v1/players/%232PY/overlay", {
    method: "GET",
  });
});

it("gives the day's totals and live Rank from one lightweight overlay call", async () => {
  mocks.requestJsonRaw.mockResolvedValue({
    status: 200,
    payload: apiOverlayPlayer("#2PL", true, 12),
    etag: null,
  });
  const overlay = await overlayFor("#2PL");
  expect(overlay.rank).toBe(12);
  expect(overlay.day).toMatchObject({
    number: 4,
    of: 28,
    gained: 120,
    lost: 80,
    net: 40,
  });
  expect(mocks.requestJsonRaw).toHaveBeenCalledTimes(1);
});

it("maps a 404 player overlay response to missing state", async () => {
  mocks.requestJsonRaw.mockResolvedValue({
    status: 404,
    payload: { error: "player_not_found" },
    etag: null,
  });
  expect(await overlayFor("#2PR")).toEqual({ tag: "#2PR", state: "missing" });
});

it("returns ETag and 304 Not Modified with private no-cache on player overlay polls", async () => {
  mocks.requestJsonRaw.mockResolvedValue({
    status: 200,
    payload: apiOverlayPlayer("#2PG", true, 7),
    etag: null,
  });
  const first = (await overlayResponse("#2PG")) as unknown as {
    data: OverlayPlayer;
    init: { headers: Record<string, string> };
  };
  expect(first.data.rank).toBe(7);
  expect(first.init.headers["Cache-Control"]).toBe("private, no-cache");
  const etag = first.init.headers.ETag;
  expect(etag).toMatch(/^W\/"/);

  const second = (await overlayResponse("#2PG", etag)) as Response;
  expect(second).toBeInstanceOf(Response);
  expect(second.status).toBe(304);
  expect(second.headers.get("cache-control")).toBe("private, no-cache");
  expect(second.headers.get("etag")).toBe(etag);
  expect(await second.text()).toBe("");
});

it("forwards If-None-Match and include_contract=0 on overlay settings polls with private no-cache", async () => {
  const link = "A".repeat(22);
  mocks.requestJsonRaw.mockResolvedValueOnce({
    status: 200,
    payload: {
      kind: "obs-overlay-link",
      settings_contract: DOMAIN.overlay,
      settings: { w: "366", h: "222" },
      version: 2,
      tag: "#2PP",
    },
    etag: 'W/"v2-2PP"',
  });
  const first = (await settingsLoader({
    params: { link },
    request: new Request(`https://clashlens.example/o/${link}/settings`),
  } as Parameters<typeof settingsLoader>[0])) as unknown as {
    data: { version: number; settingsContract?: unknown };
    init: { headers: Record<string, string> };
  };
  expect(first.data.version).toBe(2);
  expect(first.data.settingsContract).toBeDefined();
  expect(first.init.headers["Cache-Control"]).toBe("private, no-cache");
  expect(first.init.headers["Referrer-Policy"]).toBe("no-referrer");
  expect(first.init.headers.ETag).toBe('W/"v2-2PP"');

  mocks.requestJsonRaw.mockResolvedValueOnce({
    status: 304,
    payload: {},
    etag: 'W/"v2-2PP"',
  });
  const unchanged = (await settingsLoader({
    params: { link },
    request: new Request(
      `https://clashlens.example/o/${link}/settings?include_contract=0`,
      { headers: { "If-None-Match": 'W/"v2-2PP"' } },
    ),
  } as Parameters<typeof settingsLoader>[0])) as Response;
  expect(mocks.requestJsonRaw).toHaveBeenLastCalledWith(
    `/v1/overlays/${link}?include_contract=0`,
    { method: "GET", ifNoneMatch: 'W/"v2-2PP"' },
  );
  expect(unchanged).toBeInstanceOf(Response);
  expect(unchanged.status).toBe(304);
  expect(unchanged.headers.get("cache-control")).toBe("private, no-cache");
  expect(unchanged.headers.get("referrer-policy")).toBe("no-referrer");
  expect(unchanged.headers.get("etag")).toBe('W/"v2-2PP"');
  expect(await unchanged.text()).toBe("");
});

it("keeps at most 2,000 players' reads, dropping the oldest first", async () => {
  vi.useFakeTimers({ toFake: ["Date"], now: 1_790_000_000_000 });
  try {
    mocks.requestJsonRaw.mockImplementation(async (target: string) => {
      const encoded = target.split("/")[3];
      const tag = decodeURIComponent(encoded);
      return { status: 200, payload: apiOverlayPlayer(tag, true), etag: null };
    });
    await getOverlayPlayer("#OLDEST");
    await getOverlayPlayer("#OLDEST");
    expect(mocks.requestJsonRaw).toHaveBeenCalledTimes(1);
    for (let index = 0; index < 2_000; index += 1) await getOverlayPlayer(`#P${index}`);
    await getOverlayPlayer("#P1999");
    expect(mocks.requestJsonRaw).toHaveBeenCalledTimes(2_001);
    await getOverlayPlayer("#OLDEST");
    expect(mocks.requestJsonRaw).toHaveBeenCalledTimes(2_002);
  } finally {
    vi.useRealTimers();
  }
});

it("decompresses gzipped private API replies and still enforces the 2 MiB decompressed cap", async () => {
  const actualTransport = await vi.importActual<
    typeof import("../../app/services/python-transport.server")
  >("../../app/services/python-transport.server");
  const server = createServer((req, res) => {
    const accept = req.headers["accept-encoding"] ?? "";
    if (req.url === "/v1/gzip-ok") {
      const raw = Buffer.from(JSON.stringify({ kind: "ok", pad: "x".repeat(8192) }));
      const gz = gzipSync(raw);
      res.writeHead(200, {
        "content-type": "application/json",
        ...(accept.includes("gzip") ? { "content-encoding": "gzip" } : {}),
        "content-length": String(accept.includes("gzip") ? gz.length : raw.length),
      });
      res.end(accept.includes("gzip") ? gz : raw);
      return;
    }
    // Compresses to ~4 KB on the wire, but expands to >2 MiB uncompressed.
    const bomb = Buffer.from(
      JSON.stringify({ kind: "bomb", pad: "a".repeat(2 * 1024 * 1024 + 1024) }),
    );
    const gz = gzipSync(bomb);
    res.writeHead(200, {
      "content-type": "application/json",
      "content-encoding": "gzip",
      "content-length": String(gz.length),
    });
    res.end(gz);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("unexpected address");
  const prevUrl = process.env.CLASHLENS_PYTHON_API_URL;
  const prevSecret = process.env.CLASHLENS_PYTHON_HMAC_SECRET_B64;
  process.env.CLASHLENS_PYTHON_API_URL = `http://127.0.0.1:${address.port}`;
  process.env.CLASHLENS_PYTHON_HMAC_SECRET_B64 = Buffer.alloc(32, 7).toString(
    "base64url",
  );
  try {
    const ok = await actualTransport.requestJsonRaw("/v1/gzip-ok", { method: "GET" });
    expect(ok.status).toBe(200);
    expect(ok.payload).toMatchObject({ kind: "ok", pad: "x".repeat(8192) });

    const tooBig = await actualTransport.requestJsonRaw("/v1/gzip-bomb", {
      method: "GET",
    });
    expect(tooBig.status).toBe(200);
    expect(tooBig.payload).toEqual({ error: "malformed" });
  } finally {
    server.close();
    if (prevUrl === undefined) delete process.env.CLASHLENS_PYTHON_API_URL;
    else process.env.CLASHLENS_PYTHON_API_URL = prevUrl;
    if (prevSecret === undefined) delete process.env.CLASHLENS_PYTHON_HMAC_SECRET_B64;
    else process.env.CLASHLENS_PYTHON_HMAC_SECRET_B64 = prevSecret;
  }
});
