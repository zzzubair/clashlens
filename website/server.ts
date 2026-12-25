import type { RequestListenerOptions } from "@react-router/node";
import { createRequestListener } from "@react-router/node";
import { createHash } from "node:crypto";
import { EventEmitter } from "node:events";
import { createReadStream } from "node:fs";
import { readdir, readFile, stat } from "node:fs/promises";
import type { IncomingMessage, RequestListener, ServerResponse } from "node:http";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { extname, join, relative, resolve } from "node:path";
import { pipeline } from "node:stream";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { brotliCompress, constants, gzip } from "node:zlib";
import type { ServerBuild } from "react-router";
import { loadPublicOrigin } from "./app/server/public-origin.server.ts";

const MIN_COMPRESS_BYTES = 256;
const brotliCompressAsync = promisify(brotliCompress);
const gzipAsync = promisify(gzip);

const serverRequire = createRequire(
  import.meta.resolve("@react-router/serve/package.json"),
);
const compression = serverRequire("compression") as (options: {
  threshold: number;
  flush?: number;
  brotli?: { params?: Record<number, number> };
}) => (request: IncomingMessage, response: ServerResponse, next: () => void) => void;
const compressStream = compression({
  threshold: MIN_COMPRESS_BYTES,
  flush: constants.Z_SYNC_FLUSH,
  brotli: {
    params: {
      [constants.BROTLI_PARAM_QUALITY]: 5,
      [constants.BROTLI_PARAM_MODE]: constants.BROTLI_MODE_TEXT,
    },
  },
});

const SEND_SMALL_WRITES_TOGETHER_WITHIN_MS = 10;

function sendSmallBrotliWritesTogether(
  response: ServerResponse & { flush?: () => void },
) {
  const write = response.write;
  let headSent = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const send = () => {
    timer = undefined;
    response.flush?.();
  };
  response.write = function (this: ServerResponse, ...args: unknown[]) {
    const more = Reflect.apply(write, this, args) as boolean;
    if (response.getHeader("Content-Encoding") !== "br") return more;
    if (headSent) timer ??= setTimeout(send, SEND_SMALL_WRITES_TOGETHER_WITHIN_MS);
    else send();
    headSent = true;
    return more;
  } as typeof response.write;
  response.once("close", () => clearTimeout(timer));
}

function relayDrain(response: ServerResponse) {
  const drains = new EventEmitter();
  const compressedOn = response.on;
  const removeListener = response.removeListener;
  let relaying = false;
  response.on = response.addListener = function (
    this: ServerResponse,
    event: string | symbol,
    listener: (...args: unknown[]) => void,
  ) {
    if (event !== "drain") return compressedOn.call(this, event, listener);
    if (!relaying) {
      relaying = true;
      compressedOn.call(this, "drain", () => drains.emit("drain"));
    }
    drains.on("drain", listener);
    return this;
  } as typeof response.on;
  response.off = response.removeListener = function (
    this: ServerResponse,
    event: string | symbol,
    listener: (...args: unknown[]) => void,
  ) {
    if (event !== "drain") return removeListener.call(this, event, listener);
    drains.removeListener("drain", listener);
    return this;
  } as typeof response.removeListener;
}

const PRECOMPRESSED_EXTENSIONS = new Set([
  ".webp",
  ".woff2",
  ".woff",
  ".png",
  ".jpg",
  ".jpeg",
  ".avif",
  ".ico",
]);

interface StaticFile {
  path: string;
  size: number;
  etag: string;
  contentType: string;
  cacheControl: string;
  br?: Buffer;
  gzip?: Buffer;
}

const CONTENT_TYPES: Record<string, string> = {
  ".css": "text/css",
  ".js": "text/javascript",
  ".json": "application/json",
  ".webmanifest": "application/manifest+json",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
  ".avif": "image/avif",
  ".ico": "image/x-icon",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".ttf": "font/ttf",
  ".txt": "text/plain",
  ".html": "text/html",
};

// The live site. Search engines may index pages only there, and only once it
// is the configured public origin; then every preview.clashlens.net address
// moves to the same address on it. While the public origin is anything else,
// such as the preview, every host stays out of search engines.
const LIVE_ORIGIN = new URL("https://clashlens.net");
const PREVIEW_HOST = "preview.clashlens.net";
// Private, signed-in or data-only addresses, which have nothing to search for.
const LIVE_ROBOTS = `User-agent: *
Allow: /
Disallow: /account
Disallow: /auth/
Disallow: /crews
Disallow: /o/
Disallow: /resources/
Sitemap: ${LIVE_ORIGIN.origin}/sitemap.xml
`;
const CLOSED_ROBOTS = "User-agent: *\nDisallow: /\n";
const etagOfText = (text: string) =>
  `"${createHash("sha256").update(text).digest("base64url").slice(0, 16)}"`;
const LIVE_ROBOTS_ETAG = etagOfText(LIVE_ROBOTS);
const CLOSED_ROBOTS_ETAG = etagOfText(CLOSED_ROBOTS);

function contentSecurityPolicy(frameAncestors: "'none'" | "'self'"): string {
  return `frame-ancestors ${frameAncestors}; base-uri 'self'; object-src 'none'`;
}

function weakEtagValue(etag: string): string {
  return etag.startsWith("W/") ? etag.slice(2) : etag;
}

function matchesIfNoneMatch(header: string | undefined, etag: string): boolean {
  if (!header) return false;
  const target = weakEtagValue(etag);
  for (const token of header.match(/\s*(?:\*|(?:W\/)?"[^"]*")\s*(?=,|$)/g) ?? []) {
    const value = token.trim();
    if (value === "*" || weakEtagValue(value) === target) return true;
  }
  return false;
}

function parseQuality(params: string[]): number {
  for (const param of params) {
    const [key, value] = param.split("=", 2);
    if (key?.trim().toLowerCase() === "q" && value !== undefined) {
      const parsed = Number(value.trim());
      return Number.isFinite(parsed) && parsed >= 0 && parsed <= 1 ? parsed : -1;
    }
  }
  return 1;
}

function selectEncoding(
  acceptEncoding: string | undefined,
  file: Pick<StaticFile, "br" | "gzip">,
): "br" | "gzip" | "identity" | undefined {
  if (!acceptEncoding) return "identity";
  const explicit = new Map<string, number>();
  for (const entry of acceptEncoding.split(",")) {
    const [rawCoding, ...params] = entry.split(";");
    const rawName = rawCoding?.trim().toLowerCase();
    if (!rawName) continue;
    const coding = rawName === "x-gzip" ? "gzip" : rawName;
    const quality = parseQuality(params);
    if (quality < 0) continue;
    explicit.set(coding, quality);
  }
  const wildcard = explicit.get("*") ?? 0;
  const weight = (coding: "br" | "gzip") =>
    explicit.has(coding) ? explicit.get(coding)! : wildcard;
  const brWeight = file.br ? weight("br") : 0;
  const gzipWeight = file.gzip ? weight("gzip") : 0;
  const identityWeight = explicit.has("identity") ? explicit.get("identity")! : 0;
  let best: "br" | "gzip" | "identity" = "identity";
  let bestWeight = 0;
  for (const [coding, q] of [
    ["br", brWeight],
    ["gzip", gzipWeight],
    ["identity", identityWeight],
  ] as const) {
    if (q > bestWeight) {
      best = coding;
      bestWeight = q;
    }
  }
  const identityRefused = explicit.has("identity")
    ? explicit.get("identity") === 0
    : explicit.get("*") === 0;
  return best === "identity" && identityRefused ? undefined : best;
}

function refuseEncodings(response: ServerResponse) {
  response.setHeader("Cache-Control", "no-store");
  response.setHeader("Vary", "Accept-Encoding");
  response.writeHead(406).end();
}

async function loadStaticFile(
  directory: string,
  path: string,
): Promise<[string, StaticFile]> {
  const name = relative(directory, path);
  const metadata = await stat(path);
  const pathname = `/${name}`;
  const extension = extname(path).toLowerCase();
  const compressible =
    !PRECOMPRESSED_EXTENSIONS.has(extension) && metadata.size >= MIN_COMPRESS_BYTES;
  let br: Buffer | undefined;
  let gz: Buffer | undefined;
  if (compressible) {
    const raw = await readFile(path);
    const [brBuffer, gzBuffer] = await Promise.all([
      brotliCompressAsync(raw, {
        params: {
          [constants.BROTLI_PARAM_QUALITY]: 11,
          [constants.BROTLI_PARAM_MODE]: constants.BROTLI_MODE_TEXT,
          [constants.BROTLI_PARAM_SIZE_HINT]: raw.byteLength,
        },
      }),
      gzipAsync(raw, { level: 9 }),
    ]);
    if (brBuffer.byteLength < raw.byteLength) br = brBuffer;
    if (gzBuffer.byteLength < raw.byteLength) gz = gzBuffer;
  }
  return [
    pathname,
    {
      path,
      size: metadata.size,
      etag: `W/"${metadata.size}-${metadata.mtimeMs}"`,
      contentType: CONTENT_TYPES[extension] ?? "application/octet-stream",
      cacheControl: pathname.startsWith("/assets/")
        ? "public, max-age=31536000, immutable"
        : pathname.startsWith("/fonts/") || pathname.startsWith("/images/")
          ? "public, max-age=604800, stale-while-revalidate=86400"
          : "public, max-age=3600",
      br,
      gzip: gz,
    },
  ];
}

export async function createWebsiteServer(
  build: ServerBuild,
  clientDirectory: string,
  publicOrigin = process.env.CLASHLENS_PUBLIC_ORIGIN,
) {
  // ops allows an unset origin (no sign-in); such a host is never the live site.
  const origin = publicOrigin?.trim()
    ? loadPublicOrigin(publicOrigin, process.env.NODE_ENV === "production")
    : undefined;
  const live = origin?.origin === LIVE_ORIGIN.origin;
  // Only files found in the built public directory can be served. No request
  // pathname is ever resolved against the filesystem, and symlinks are excluded.
  const directory = resolve(clientDirectory);
  const filePaths: string[] = [];
  for (const item of await readdir(directory, { recursive: true, withFileTypes: true })) {
    const path = join(item.parentPath, item.name);
    const name = relative(directory, path);
    if (item.isFile() && !name.split("/").some((part) => part.startsWith("."))) {
      filePaths.push(path);
    }
  }
  const files = new Map<string, StaticFile>(
    await Promise.all(filePaths.map((path) => loadStaticFile(directory, path))),
  );
  const entry = build.entry.module as typeof build.entry.module & {
    getLoadContext: NonNullable<RequestListenerOptions["getLoadContext"]>;
  };
  if (typeof entry.getLoadContext !== "function")
    throw new Error("Missing socket context adapter");
  const listener = createRequestListener({
    // HTTPS ends at the proxy, so a page request reaches React Router as
    // http:// while the browser's Origin says https://. React Router 8.4+
    // refuses that form post unless the host is allowed; each action still
    // checks the exact public origin itself.
    build: origin ? { ...build, allowedActionOrigins: [origin.host] } : build,
    getLoadContext: entry.getLoadContext,
  });
  const handleRequest: RequestListener = async (request, response) => {
    // No other site may show these pages inside a frame, so it cannot overlay
    // them to trick a click. X-Frame-Options covers older browsers. Pages
    // never use a <base> tag or plugins, browsers keep each answer's declared
    // type, and other sites see only the origin a visitor came from; a route
    // may still set a stricter Referrer-Policy of its own.
    response.setHeader("Content-Security-Policy", contentSecurityPolicy("'none'"));
    response.setHeader("X-Frame-Options", "DENY");
    response.setHeader("X-Content-Type-Options", "nosniff");
    response.setHeader("Referrer-Policy", "strict-origin-when-cross-origin");
    let url: URL;
    let pathname: string;
    try {
      url = new URL(request.url ?? "/", "http://localhost");
      pathname = decodeURIComponent(url.pathname);
    } catch {
      response.writeHead(400).end();
      return;
    }
    const host = request.headers.host?.toLowerCase();
    if (live && host === PREVIEW_HOST) {
      // An hour's caching keeps a rollback to the preview quick for browsers.
      response.setHeader("Cache-Control", "max-age=3600");
      response.writeHead(301, {
        // A path is never read as another host: it always follows the origin.
        Location: `${LIVE_ORIGIN.origin}${url.pathname}${url.search}`,
      });
      response.end();
      return;
    }
    const indexable = live && host === LIVE_ORIGIN.host;
    if (!indexable) response.setHeader("X-Robots-Tag", "noindex, nofollow");
    if (pathname === "/robots.txt" && ["GET", "HEAD"].includes(request.method ?? "")) {
      const body = indexable ? LIVE_ROBOTS : CLOSED_ROBOTS;
      const etag = indexable ? LIVE_ROBOTS_ETAG : CLOSED_ROBOTS_ETAG;
      response.setHeader("Cache-Control", "public, max-age=3600");
      response.setHeader("ETag", etag);
      if (!selectEncoding(request.headers["accept-encoding"], {})) {
        refuseEncodings(response);
        return;
      }
      if (matchesIfNoneMatch(request.headers["if-none-match"], etag)) {
        response.writeHead(304).end();
        return;
      }
      response.setHeader("Content-Type", "text/plain; charset=utf-8");
      response.setHeader("Content-Length", Buffer.byteLength(body));
      response.end(request.method === "HEAD" ? undefined : body);
      return;
    }
    // The OBS overlay's preview, which has nothing to click, shows inside its
    // own account page.
    if (pathname === "/account/obs-overlay/preview") {
      response.setHeader("Content-Security-Policy", contentSecurityPolicy("'self'"));
      response.setHeader("X-Frame-Options", "SAMEORIGIN");
    }
    const file = files.get(pathname);
    if (!file || !["GET", "HEAD"].includes(request.method ?? "")) {
      compressStream(request, response, () => {
        sendSmallBrotliWritesTogether(response);
        relayDrain(response);
        listener(request, response);
      });
      return;
    }
    try {
      response.setHeader("Cache-Control", file.cacheControl);
      response.setHeader("ETag", file.etag);
      if (file.br || file.gzip) response.setHeader("Vary", "Accept-Encoding");
      const encoding = selectEncoding(request.headers["accept-encoding"], file);
      if (!encoding) {
        refuseEncodings(response);
        return;
      }
      if (matchesIfNoneMatch(request.headers["if-none-match"], file.etag)) {
        response.writeHead(304).end();
        return;
      }
      response.setHeader("Content-Type", file.contentType);
      const compressed =
        encoding === "br" ? file.br : encoding === "gzip" ? file.gzip : undefined;
      if (compressed) {
        response.setHeader("Content-Encoding", encoding);
        response.setHeader("Content-Length", compressed.byteLength);
        response.end(request.method === "HEAD" ? undefined : compressed);
        return;
      }
      response.setHeader("Content-Length", file.size);
      if (request.method === "HEAD") {
        response.end();
        return;
      }
      const onError = (error: NodeJS.ErrnoException | null) => {
        if (error) response.destroy();
      };
      pipeline(createReadStream(file.path), response, onError);
    } catch {
      response.writeHead(500).end();
    }
  };
  return createServer(handleRequest);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.env.NODE_ENV ??= "production";
  const buildPath = "./build/server/index.js";
  const build = await import(buildPath);
  const server = await createWebsiteServer(build, "./build/client");
  server.listen(Number(process.env.PORT ?? 3000), process.env.HOST ?? "0.0.0.0");
  for (const signal of ["SIGINT", "SIGTERM"] as const) {
    process.once(signal, () => server.close());
  }
}
