vi.mock("../../app/services/players.server", () => ({
  requestRefresh: async () => ({ state: "queued" }),
}));

import { createHash } from "node:crypto";
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import type { Server } from "node:http";
import { request as httpRequest } from "node:http";
import { join } from "node:path";
import { getDefaultHighWaterMark } from "node:stream";
import {
  brotliCompressSync,
  brotliDecompressSync,
  constants,
  gunzipSync,
  gzipSync,
} from "node:zlib";
import type { ServerBuild } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { action } from "../../app/routes/refresh";
import { clearPublicRefreshLimits } from "../../app/server/abuse.server";
import { createClientAddressContext } from "../../app/server/client-address.server";
import { createWebsiteServer } from "../../server";

vi.mock("../../app/services/python.server", () => ({
  createPythonClient: () => ({ requestRefresh: async () => ({ state: "queued" }) }),
}));
vi.mock("../../app/server/config.server", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../app/server/config.server")>()),
  getWebsiteConfig: () => ({ publicOrigin: new URL("https://clashlens.example") }),
}));

let directory: string;
let build: ServerBuild;
let server: Server;
let port: number;
let sendMiddleChunk: () => void;
let releaseStream: () => void;
const pageText = "Player page content. ".repeat(200);
const routeData = "Player route data. ".repeat(200);
const boardParts = Array.from({ length: 20 }, (_, part) =>
  Array.from({ length: 1500 }, (_, row) => {
    const place = part * 1500 + row + 1;
    return `<tr><td>${place}</td><td>#${place.toString(36).toUpperCase()}PQ2</td><td>Clasher ${place}</td><td>${5800 - Math.floor(place / 9)}</td><td>${(row % 8) + 1}</td><td>${97 - (row % 13)}%</td></tr>`;
  }).join(""),
);
const piecesText = boardParts.slice(0, 3).join("");
const reactWriteSize = 2048;
const pieces = Array.from(
  { length: Math.ceil(piecesText.length / reactWriteSize) },
  (_, index) => piecesText.slice(index * reactWriteSize, (index + 1) * reactWriteSize),
);
const appAsset = "window.example = true;\n".repeat(40);
const tinyAsset = "window.tiny = 1;";
const incompressibleAsset = Buffer.concat(
  Array.from({ length: 16 }, (_, index) =>
    createHash("sha256").update(`incompressible-${index}`).digest(),
  ),
);
// Browsers request these paths on their own, whether or not a page links them.
const icons = {
  "/favicon.ico": 32,
  "/apple-touch-icon.png": 180,
  "/apple-touch-icon-precomposed.png": 180,
  "/apple-touch-icon-120x120-precomposed.png": 120,
};

beforeEach(async () => {
  clearPublicRefreshLimits();
  directory = await mkdtemp(join(process.cwd(), "node_modules/.website-server-test-"));
  await mkdir(join(directory, "assets"));
  await mkdir(join(directory, "fonts"));
  await mkdir(join(directory, "images"));
  await writeFile(join(directory, "assets", "app.js"), appAsset);
  await writeFile(join(directory, "assets", "tiny.js"), tinyAsset);
  await writeFile(join(directory, "assets", "incompressible.js"), incompressibleAsset);
  await writeFile(join(directory, "fonts", "test.woff2"), "font-bytes");
  await writeFile(join(directory, "images", "test.webp"), "img-bytes");
  await writeFile(join(directory, "site.webmanifest"), '{"name":"Clash Lens"}');
  await writeFile(join(directory, ".secret"), "must not be served");
  for (const icon of Object.keys(icons))
    await copyFile(join("public", icon), join(directory, icon));
  const firstReceived = new Promise<void>((resolve) => {
    sendMiddleChunk = resolve;
  });
  const streamFinished = new Promise<void>((resolve) => {
    releaseStream = resolve;
  });
  build = {
    entry: {
      module: {
        default: (_request: Request, status: number, headers: Headers) => {
          if (status === 404) return new Response("Not found", { status });
          headers.set("Content-Type", "text/html");
          headers.set("Vary", "Origin");
          return new Response(
            new ReadableStream({
              start(controller) {
                controller.enqueue(new TextEncoder().encode(pageText));
                controller.close();
              },
            }),
            { status, headers },
          );
        },
        getLoadContext: createClientAddressContext({
          CLASHLENS_TRUSTED_PROXY_IP: "127.0.0.2",
        }),
      },
    },
    routes: {
      root: {
        id: "root",
        path: "",
        module: { default: () => null },
      },
      player: {
        id: "player",
        parentId: "root",
        path: "players/:tag",
        module: { default: () => null, loader: () => ({ result: routeData }) },
      },
      response: {
        id: "response",
        parentId: "root",
        path: "responses/:kind",
        module: {
          loader: ({ params }: { params: { kind: string } }) => {
            if (params.kind === "stream") {
              return new Response(
                new ReadableStream({
                  async start(controller) {
                    controller.enqueue(new TextEncoder().encode("first chunk"));
                    await firstReceived;
                    controller.enqueue(new TextEncoder().encode("middle chunk"));
                    await streamFinished;
                    controller.enqueue(new TextEncoder().encode("last chunk"));
                    controller.close();
                  },
                }),
                { headers: { "Content-Type": "text/plain" } },
              );
            }
            if (params.kind === "board") {
              let part = 0;
              return new Response(
                new ReadableStream({
                  pull(controller) {
                    if (part < boardParts.length)
                      controller.enqueue(new TextEncoder().encode(boardParts[part++]));
                    else controller.close();
                  },
                }),
                { headers: { "Content-Type": "text/html" } },
              );
            }
            if (params.kind === "pieces" || params.kind === "slow-pieces") {
              const left = [...pieces];
              let pauses = params.kind === "slow-pieces" ? 20 : 0;
              return new Response(
                new ReadableStream({
                  async pull(controller) {
                    if (pauses-- > 0)
                      await new Promise((resolve) => setTimeout(resolve, 12));
                    const piece = left.shift();
                    if (piece) controller.enqueue(new TextEncoder().encode(piece));
                    else controller.close();
                  },
                }),
                { headers: { "Content-Type": "text/html" } },
              );
            }
            if (params.kind === "tiny") {
              return new Response("ok", {
                headers: { "Content-Type": "text/plain", "Content-Length": "2" },
              });
            }
            return new Response(
              params.kind === "encoded" ? gzipSync(pageText) : pageText,
              {
                headers: {
                  "Content-Type": params.kind === "binary" ? "image/png" : "text/plain",
                  ...(params.kind === "encoded" ? { "Content-Encoding": "gzip" } : {}),
                  ...(params.kind === "untransformed"
                    ? { "Cache-Control": "no-transform" }
                    : {}),
                  ...(params.kind === "length"
                    ? { "Content-Length": String(Buffer.byteLength(pageText)) }
                    : {}),
                  ...(params.kind === "private"
                    ? { "Referrer-Policy": "no-referrer" }
                    : {}),
                },
              },
            );
          },
        },
      },
      form: {
        id: "form",
        parentId: "root",
        path: "form",
        module: { default: () => null, action: () => ({ saved: true }) },
      },
      refresh: {
        id: "refresh",
        parentId: "root",
        path: "resources/players/:tag/refresh",
        module: { action },
      },
    },
    assets: { version: "test", routes: {}, entry: { module: "" }, url: "" },
    future: {},
    ssr: true,
    isSpaMode: false,
    prerender: [],
    publicPath: "/",
    assetsBuildDirectory: directory,
    routeDiscovery: { mode: "initial", manifestPath: "/__manifest" },
  } as unknown as ServerBuild;
  await startServer(undefined);
});

async function startServer(publicOrigin: string | undefined) {
  if (server) await new Promise((resolve) => server.close(resolve));
  server = await createWebsiteServer(
    build,
    directory,
    publicOrigin ?? "https://clashlens.example",
  );
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("Missing test port");
  port = address.port;
}

afterEach(async () => {
  sendMiddleChunk?.();
  releaseStream?.();
  if (server)
    await new Promise<void>((resolve, reject) =>
      server.close((error) => (error ? reject(error) : resolve())),
    );
  if (directory) await rm(directory, { recursive: true, force: true });
});

function getResponse(
  path: string,
  encoding = "gzip",
  method = "GET",
  host?: string,
  extraHeaders?: Record<string, string>,
) {
  return new Promise<{
    status: number | undefined;
    headers: import("node:http").IncomingHttpHeaders;
    body: Buffer;
  }>((resolve, reject) => {
    const request = httpRequest(
      {
        hostname: "127.0.0.1",
        port,
        path,
        method,
        headers: {
          ...(encoding ? { "Accept-Encoding": encoding } : {}),
          ...(host ? { Host: host } : {}),
          ...extraHeaders,
        },
      },
      (response) => {
        const chunks: Buffer[] = [];
        response.on("data", (chunk: Buffer) => chunks.push(chunk));
        response.on("error", reject);
        response.on("end", () =>
          resolve({
            status: response.statusCode,
            headers: response.headers,
            body: Buffer.concat(chunks),
          }),
        );
      },
    );
    request.on("error", reject);
    request.end();
  });
}

it.each(["/players/%232PP", "/players/%232PP.data"])(
  "compresses %s and respects refused compression and HEAD",
  async (path) => {
    const expected = path.endsWith(".data") ? routeData : pageText;
    const compressed = await getResponse(path);
    expect(compressed.status).toBe(200);
    expect(compressed.headers["content-encoding"]).toBe("gzip");
    expect(compressed.headers.vary).toContain("Accept-Encoding");
    if (!path.endsWith(".data")) expect(compressed.headers.vary).toContain("Origin");
    expect(gunzipSync(compressed.body).toString()).toContain(expected);
    for (const encoding of ["identity", "gzip;q=0, identity"]) {
      const plain = await getResponse(path, encoding);
      expect(plain.headers["content-encoding"]).toBeUndefined();
      expect(plain.body.toString()).toContain(expected);
    }
    const head = await getResponse(path, "gzip", "HEAD");
    expect(head.status).toBe(200);
    expect(head.body.byteLength).toBe(0);
    expect(head.headers["content-encoding"]).toBeUndefined();
  },
);

it.each(Object.entries(icons))(
  "serves the real %s at %i pixels",
  async (path, pixels) => {
    const response = await getResponse(path, "identity");
    expect(response.status).toBe(200);
    expect(response.headers["content-type"]).toBe(
      path.endsWith(".ico") ? "image/x-icon" : "image/png",
    );
    expect(response.body.equals(await readFile(join("public", path)))).toBe(true);
    // ICO stores its first image's width in byte 6; PNG stores width at byte 16.
    const width = path.endsWith(".ico")
      ? response.body[6]
      : response.body.readUInt32BE(16);
    expect(width).toBe(pixels);
  },
);

it.each(["gzip", "deflate", "br"])(
  "streams the first and later %s page pieces before a slow final piece",
  async (encoding) => {
    const response = await fetch(`http://127.0.0.1:${port}/responses/stream`, {
      headers: { "Accept-Encoding": encoding },
    });
    try {
      expect(response.headers.get("content-encoding")).toBe(encoding);
      const reader = response.body!.getReader();
      const first = await reader.read();
      expect(new TextDecoder().decode(first.value)).toBe("first chunk");
      sendMiddleChunk();
      const middle = await reader.read();
      expect(new TextDecoder().decode(middle.value)).toBe("middle chunk");
      releaseStream();
      let rest = "";
      for (;;) {
        const chunk = await reader.read();
        if (chunk.done) break;
        rest += new TextDecoder().decode(chunk.value);
      }
      expect(rest).toBe("last chunk");
    } finally {
      sendMiddleChunk();
      releaseStream();
    }
  },
);

it.each([
  ["br", brotliDecompressSync],
  ["gzip", gunzipSync],
] as const)(
  "streams a large %s page without piling drain listeners on the compressor",
  async (encoding, decompress) => {
    const partSizes = boardParts.map((part) => Buffer.byteLength(part));
    expect(Math.min(...partSizes)).toBeGreaterThan(2 * getDefaultHighWaterMark(false));
    const warnings: string[] = [];
    const onWarning = (warning: Error) => warnings.push(warning.message);
    process.on("warning", onWarning);
    try {
      const response = await getResponse("/responses/board", encoding);
      expect(response.headers["content-encoding"]).toBe(encoding);
      expect(decompress(response.body).toString()).toBe(boardParts.join(""));
      expect(warnings).toEqual([]);
    } finally {
      process.off("warning", onWarning);
    }
  },
);

it("sends a page written in small pieces about as small as one written whole", async () => {
  const response = await getResponse("/responses/pieces", "br");
  expect(brotliDecompressSync(response.body).toString()).toBe(piecesText);
  const whole = brotliCompressSync(piecesText, {
    params: { [constants.BROTLI_PARAM_QUALITY]: 5 },
  });
  expect(response.body.length).toBeLessThan(whole.length * 1.05);
});

it.each(["gzip", "deflate"])(
  "sends a slow %s page no larger than a fast one",
  async (encoding) => {
    const fast = await getResponse("/responses/pieces", encoding);
    const slow = await getResponse("/responses/slow-pieces", encoding);
    expect(slow.headers["content-encoding"]).toBe(encoding);
    expect(slow.body.length).toBeLessThan(fast.body.length * 1.005);
  },
);

it("removes the original length when compressing and preserves existing encodings", async () => {
  const compressed = await getResponse("/responses/length");
  expect(compressed.headers["content-encoding"]).toBe("gzip");
  expect(compressed.headers["content-length"]).toBeUndefined();
  expect(gunzipSync(compressed.body).toString()).toBe(pageText);
  const encoded = await getResponse("/responses/encoded");
  expect(encoded.headers["content-encoding"]).toBe("gzip");
  expect(gunzipSync(encoded.body).toString()).toBe(pageText);
});

it.each(["binary", "untransformed"])("leaves %s responses uncompressed", async (kind) => {
  const response = await getResponse(`/responses/${kind}`);
  expect(response.headers["content-encoding"]).toBeUndefined();
  expect(response.body.toString()).toBe(pageText);
});

function refresh(peer: string, headers: Record<string, string>) {
  return new Promise<number | undefined>((resolve, reject) => {
    const request = httpRequest(
      {
        hostname: "127.0.0.1",
        port,
        localAddress: peer,
        path: "/resources/players/%232PP/refresh",
        method: "POST",
        headers: {
          Origin: "https://clashlens.example",
          "Content-Type": "application/x-www-form-urlencoded",
          ...headers,
        },
      },
      (response) => {
        response.resume();
        response.on("end", () => resolve(response.statusCode));
      },
    );
    request.on("error", reject);
    request.end("idempotencyKey=11111111-1111-4111-8111-111111111111");
  });
}

it.each(["/form", "/form.data"])(
  "accepts a page form post at %s from the https public origin behind the http proxy",
  async (path) => {
    const post = (origin: string) =>
      new Promise<number | undefined>((resolve, reject) => {
        const request = httpRequest(
          {
            hostname: "127.0.0.1",
            port,
            path,
            method: "POST",
            headers: {
              Host: "clashlens.example",
              Origin: origin,
              "Content-Type": "application/x-www-form-urlencoded",
            },
          },
          (response) => {
            response.resume();
            response.on("end", () => resolve(response.statusCode));
          },
        );
        request.on("error", reject);
        request.end("intent=save");
      });
    expect(await post("https://clashlens.example")).toBe(200);
    expect(await post("https://other.example")).toBe(400);
  },
);

it("uses the real socket peer and rejects forged headers on a direct HTTP connection", async () => {
  for (let index = 0; index < 7; index++) {
    expect(
      await refresh("127.0.0.1", {
        "X-Forwarded-For": `203.0.113.${index + 1}`,
        Forwarded: `for=203.0.113.${index + 1}`,
        "X-Real-IP": `203.0.113.${index + 1}`,
        "CF-Connecting-IP": `203.0.113.${index + 1}`,
      }),
    ).toBe(index < 6 ? 202 : 429);
  }
  // A different socket peer still has its own allowance.
  expect(await refresh("127.0.0.3", {})).toBe(202);
});

it("accepts the visitor header only on the configured proxy connection", async () => {
  for (let index = 0; index < 7; index++) {
    expect(
      await refresh("127.0.0.2", {
        "CF-Connecting-IP": "198.51.100.1",
        "X-Forwarded-For": `203.0.113.${index + 1}`,
      }),
    ).toBe(index < 6 ? 202 : 429);
  }
  expect(await refresh("127.0.0.2", { "CF-Connecting-IP": "198.51.100.2" })).toBe(202);
});

it("serves built assets with caching, compression and HEAD without exposing other files", async () => {
  const url = `http://127.0.0.1:${port}`;
  const asset = await fetch(`${url}/assets/app.js`, {
    headers: { "Accept-Encoding": "gzip" },
  });
  expect(asset.status).toBe(200);
  expect(asset.headers.get("content-type")).toBe("text/javascript");
  expect(asset.headers.get("cache-control")).toContain("immutable");
  expect(asset.headers.get("content-encoding")).toBe("gzip");
  expect(await asset.text()).toBe(appAsset);
  for (const staticPath of ["/fonts/test.woff2", "/images/test.webp"]) {
    const res = await fetch(`${url}${staticPath}`);
    expect(res.status).toBe(200);
    expect(res.headers.get("cache-control")).toBe(
      "public, max-age=604800, stale-while-revalidate=86400",
    );
  }
  const uncompressed = await fetch(`${url}/assets/app.js`, {
    headers: { "Accept-Encoding": "br;q=0, gzip;q=0.0, identity" },
  });
  expect(uncompressed.headers.get("content-encoding")).toBeNull();
  expect(await uncompressed.text()).toBe(appAsset);
  const cached = await fetch(`${url}/assets/app.js`, {
    headers: { "If-None-Match": asset.headers.get("etag")! },
  });
  expect(cached.status).toBe(304);
  const head = await fetch(`${url}/assets/app.js`, { method: "HEAD" });
  expect(head.status).toBe(200);
  expect(await head.text()).toBe("");
  const manifest = await fetch(`${url}/site.webmanifest`);
  expect(manifest.headers.get("content-type")).toBe("application/manifest+json");
  expect(await manifest.json()).toEqual({ name: "Clash Lens" });
  for (const path of ["/.secret", "/%2e%2e/package.json", "/assets/../../package.json"]) {
    expect((await fetch(`${url}${path}`)).status).toBe(404);
  }
});

it("negotiates precompressed br, gzip and identity with q-values, exact Content-Length and HEAD", async () => {
  const br = await getResponse("/assets/app.js", "gzip, deflate, br");
  expect(br.status).toBe(200);
  expect(br.headers["content-encoding"]).toBe("br");
  expect(br.headers.vary).toBe("Accept-Encoding");
  expect(br.headers["content-length"]).toBe(String(br.body.byteLength));
  expect(brotliDecompressSync(br.body).toString()).toBe(appAsset);

  const gz = await getResponse("/assets/app.js", "gzip");
  expect(gz.status).toBe(200);
  expect(gz.headers["content-encoding"]).toBe("gzip");
  expect(gz.headers.vary).toBe("Accept-Encoding");
  expect(gz.headers["content-length"]).toBe(String(gz.body.byteLength));
  expect(gunzipSync(gz.body).toString()).toBe(appAsset);
  expect(br.body.byteLength).toBeLessThan(gz.body.byteLength);

  for (const accept of ["br;q=0.5, gzip;q=0.9", "br;q=0, gzip", "br;q=0, *"]) {
    const res = await getResponse("/assets/app.js", accept);
    expect(res.headers["content-encoding"]).toBe("gzip");
    expect(res.headers["content-length"]).toBe(String(gz.body.byteLength));
  }

  for (const accept of [
    "",
    "identity",
    "br;q=0, gzip;q=0, identity",
    "identity;q=1, gzip;q=0.5",
  ]) {
    const plain = await getResponse("/assets/app.js", accept);
    expect(plain.headers["content-encoding"]).toBeUndefined();
    expect(plain.headers["content-length"]).toBe(String(Buffer.byteLength(appAsset)));
    expect(plain.body.toString()).toBe(appAsset);
  }

  const headBr = await getResponse("/assets/app.js", "br, gzip", "HEAD");
  expect(headBr.status).toBe(200);
  expect(headBr.body.byteLength).toBe(0);
  expect(headBr.headers["content-encoding"]).toBe("br");
  expect(headBr.headers["content-length"]).toBe(String(br.body.byteLength));
  expect(headBr.headers.vary).toBe("Accept-Encoding");

  const headPlain = await getResponse("/assets/app.js", "identity", "HEAD");
  expect(headPlain.status).toBe(200);
  expect(headPlain.body.byteLength).toBe(0);
  expect(headPlain.headers["content-encoding"]).toBeUndefined();
  expect(headPlain.headers["content-length"]).toBe(String(Buffer.byteLength(appAsset)));
});

it("returns 304 Not Modified without Content-Encoding", async () => {
  const fresh = await getResponse("/assets/app.js", "br, gzip");
  const etag = fresh.headers.etag!;
  const strong = etag.replace(/^W\//, "");

  for (const ifNoneMatch of [etag, strong, `"other", ${etag}, "another"`, "*"]) {
    const cached = await getResponse("/assets/app.js", "br, gzip", "GET", undefined, {
      "If-None-Match": ifNoneMatch,
    });
    expect(cached.status).toBe(304);
    expect(cached.body.byteLength).toBe(0);
    expect(cached.headers["content-encoding"]).toBeUndefined();
    expect(cached.headers["content-length"]).toBeUndefined();
    expect(cached.headers.etag).toBe(etag);
    expect(cached.headers.vary).toBe("Accept-Encoding");
  }

  const miss = await getResponse("/assets/app.js", "br, gzip", "GET", undefined, {
    "If-None-Match": '"different"',
  });
  expect(miss.status).toBe(200);
  expect(miss.headers["content-encoding"]).toBe("br");
});

it.each([
  ["/assets/app.js", "br;q=0, gzip;q=0, identity;q=0"],
  ["/assets/app.js", "deflate, *;q=0"],
  ["/assets/tiny.js", "br, gzip, identity;q=0"],
  ["/robots.txt", "identity;q=0"],
  ["/robots.txt", "*;q=0"],
])("refuses %s when %s rules out every version it has", async (path, accept) => {
  for (const [method, conditions] of [
    ["GET", {}],
    ["HEAD", {}],
    ["GET", { "If-None-Match": "*" }],
    ["HEAD", { "If-None-Match": "*" }],
  ] as const) {
    const refused = await getResponse(path, accept, method, undefined, conditions);
    expect(refused.status).toBe(406);
    expect(refused.body.byteLength).toBe(0);
    expect(refused.headers["content-encoding"]).toBeUndefined();
    expect(refused.headers["cache-control"]).toBe("no-store");
    expect(refused.headers.vary).toBe("Accept-Encoding");
  }
});

it("never expands tiny or incompressible static files", async () => {
  const tiny = await getResponse("/assets/tiny.js", "br, gzip");
  expect(tiny.status).toBe(200);
  expect(tiny.headers["content-encoding"]).toBeUndefined();
  expect(tiny.headers.vary).toBeUndefined();
  expect(tiny.headers["content-length"]).toBe(String(Buffer.byteLength(tinyAsset)));
  expect(tiny.body.toString()).toBe(tinyAsset);

  const random = await getResponse("/assets/incompressible.js", "br, gzip");
  expect(random.status).toBe(200);
  expect(random.headers["content-encoding"]).toBeUndefined();
  expect(random.headers.vary).toBeUndefined();
  expect(random.headers["content-length"]).toBe(String(incompressibleAsset.byteLength));
  expect(random.body.equals(incompressibleAsset)).toBe(true);
});

it("compresses dynamic pages and route data with Brotli and skips tiny responses", async () => {
  for (const [path, expected] of [
    ["/players/%232PP", pageText],
    ["/players/%232PP.data", routeData],
  ] as const) {
    const br = await getResponse(path, "br");
    expect(br.status).toBe(200);
    expect(br.headers["content-encoding"]).toBe("br");
    expect(br.headers.vary).toContain("Accept-Encoding");
    expect(brotliDecompressSync(br.body).toString()).toContain(expected);
  }

  const tiny = await getResponse("/responses/tiny", "br, gzip");
  expect(tiny.status).toBe(200);
  expect(tiny.headers["content-encoding"]).toBeUndefined();
  expect(tiny.body.toString()).toBe("ok");
});

it("serves /robots.txt with ETag, Content-Length and 304 Not Modified", async () => {
  const closed = await getResponse("/robots.txt", "br, gzip", "GET", "clashlens.net");
  expect(closed.status).toBe(200);
  expect(closed.headers.etag).toBeDefined();
  expect(closed.headers["content-length"]).toBe(String(closed.body.byteLength));
  expect(closed.headers["content-encoding"]).toBeUndefined();

  await startServer("https://clashlens.net");
  const live = await getResponse("/robots.txt", "br, gzip", "GET", "clashlens.net");
  expect(live.status).toBe(200);
  expect(live.headers.etag).toBeDefined();
  expect(live.headers.etag).not.toBe(closed.headers.etag);
  expect(live.headers["content-length"]).toBe(String(live.body.byteLength));

  for (const ifNoneMatch of [
    live.headers.etag!,
    `W/${live.headers.etag!}`,
    `"old", ${live.headers.etag!}`,
    "*",
  ]) {
    const cached = await getResponse("/robots.txt", "br, gzip", "GET", "clashlens.net", {
      "If-None-Match": ifNoneMatch,
    });
    expect(cached.status).toBe(304);
    expect(cached.body.byteLength).toBe(0);
    expect(cached.headers["content-encoding"]).toBeUndefined();
    expect(cached.headers.etag).toBe(live.headers.etag);
  }

  const stale = await getResponse("/robots.txt", "br, gzip", "GET", "clashlens.net", {
    "If-None-Match": closed.headers.etag!,
  });
  expect(stale.status).toBe(200);
});

it("forbids framing on pages, route data, files, refusals and bad requests", async () => {
  const url = `http://127.0.0.1:${port}`;
  for (const path of [
    "/players/%232PP",
    "/players/%232PP.data",
    "/assets/app.js",
    "/.secret",
    "/%E0",
  ]) {
    const response = await fetch(`${url}${path}`);
    expect(response.headers.get("content-security-policy")).toBe(
      "frame-ancestors 'none'; base-uri 'self'; object-src 'none'",
    );
    expect(response.headers.get("x-frame-options")).toBe("DENY");
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("referrer-policy")).toBe(
      "strict-origin-when-cross-origin",
    );
  }
});

it("keeps a route's own stricter Referrer-Policy", async () => {
  const response = await fetch(`http://127.0.0.1:${port}/responses/private`);
  expect(response.headers.get("referrer-policy")).toBe("no-referrer");
});

it("lets only the OBS overlay's preview show inside a Clash Lens page", async () => {
  const url = `http://127.0.0.1:${port}`;
  const preview = await fetch(`${url}/account/obs-overlay/preview?p=2PP`);
  expect(preview.headers.get("content-security-policy")).toBe(
    "frame-ancestors 'self'; base-uri 'self'; object-src 'none'",
  );
  expect(preview.headers.get("x-frame-options")).toBe("SAMEORIGIN");
  const overlay = await fetch(`${url}/o/AAAAAAAAAAAAAAAAAAAAAA`);
  expect(overlay.headers.get("x-frame-options")).toBe("DENY");
});

it("keeps every host out of search engines while the public origin is the preview", async () => {
  await startServer("https://preview.clashlens.net");
  for (const host of ["preview.clashlens.net", "clashlens.net"]) {
    for (const path of ["/players/%232PP", "/assets/app.js", "/players/%232PP.data"]) {
      const response = await getResponse(path, "identity", "GET", host);
      expect(response.status).toBe(200);
      expect(response.headers["x-robots-tag"]).toBe("noindex, nofollow");
    }
    const robots = await getResponse("/robots.txt", "identity", "GET", host);
    expect(robots.headers["content-type"]).toBe("text/plain; charset=utf-8");
    expect(robots.body.toString()).toBe("User-agent: *\nDisallow: /\n");
  }
});

it.each(["https://clashlens.net", "https://clashlens.net/"])(
  "lets search engines read clashlens.net once %s is the public origin",
  async (publicOrigin) => {
    await startServer(publicOrigin);
    for (const path of ["/players/%232PP", "/assets/app.js"]) {
      const response = await getResponse(path, "identity", "GET", "clashlens.net");
      expect(response.status).toBe(200);
      expect(response.headers["x-robots-tag"]).toBeUndefined();
    }
    const robots = await getResponse("/robots.txt", "identity", "GET", "clashlens.net");
    expect(robots.body.toString()).toContain("Allow: /\n");
    expect(robots.body.toString()).not.toContain("Disallow: /\n");
    expect(robots.body.toString()).toContain("Disallow: /account\n");
    expect(robots.body.toString()).toContain(
      "Sitemap: https://clashlens.net/sitemap.xml\n",
    );
    const head = await getResponse("/robots.txt", "identity", "HEAD", "clashlens.net");
    expect(head.status).toBe(200);
    expect(head.body.byteLength).toBe(0);
    // Only the live host is indexed, whatever else reaches the website.
    const loopback = await getResponse(
      "/players/%232PP",
      "identity",
      "GET",
      "127.0.0.1:3000",
    );
    expect(loopback.headers["x-robots-tag"]).toBe("noindex, nofollow");
    const preview = await getResponse("/x", "identity", "GET", "preview.clashlens.net");
    expect(preview.headers.location).toBe("https://clashlens.net/x");
  },
);

it("moves every preview address to the same address on clashlens.net", async () => {
  const path = "/leaderboards/tracked?view=live&page=2";
  await startServer("https://preview.clashlens.net");
  const page = await getResponse(
    "/players/%232PP",
    "identity",
    "GET",
    "preview.clashlens.net",
  );
  expect(page.status).toBe(200);
  await startServer("https://clashlens.net");
  for (const [request, location] of [
    [path, `https://clashlens.net${path}`],
    ["/players/%232PP", "https://clashlens.net/players/%232PP"],
    ["/assets/app.js", "https://clashlens.net/assets/app.js"],
    ["/robots.txt", "https://clashlens.net/robots.txt"],
    // A path that looks like another host stays a path on clashlens.net.
    ["//example.com/x?y=1", "https://clashlens.net/x?y=1"],
  ]) {
    for (const method of ["GET", "HEAD", "POST"]) {
      const response = await getResponse(
        request,
        "identity",
        method,
        "Preview.ClashLens.net",
      );
      expect(response.status).toBe(301);
      expect(response.headers.location).toBe(location);
    }
  }
});

it.each([
  "https://clashlens.net/extra",
  "https://clashlens.net/?query=1",
  "https://clashlens.net/#fragment",
  "ftp://clashlens.net/",
])("refuses invalid public-origin config %s before serving", async (origin) => {
  await expect(createWebsiteServer(build, directory, origin)).rejects.toThrow(
    "website login configuration is invalid",
  );
});

it("serves a host without a public origin as a closed, non-live site", async () => {
  if (server) await new Promise((resolve) => server.close(resolve));
  server = await createWebsiteServer(build, directory, "");
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("Missing test port");
  port = address.port;
  const robots = await getResponse("/robots.txt", "identity", "GET", "clashlens.net");
  expect(robots.body.toString()).toBe("User-agent: *\nDisallow: /\n");
});
