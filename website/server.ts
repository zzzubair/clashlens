import type { RequestListenerOptions } from "@react-router/node";
import { createRequestListener } from "@react-router/node";
import { createReadStream } from "node:fs";
import { readdir, stat } from "node:fs/promises";
import type { IncomingMessage, RequestListener, ServerResponse } from "node:http";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { extname, join, relative, resolve } from "node:path";
import { pipeline } from "node:stream";
import { fileURLToPath } from "node:url";
import { constants } from "node:zlib";
import type { ServerBuild } from "react-router";
import { loadPublicOrigin } from "./app/server/public-origin.server.ts";

const serverRequire = createRequire(
  import.meta.resolve("@react-router/serve/package.json"),
);
const compression = serverRequire("compression") as (options: {
  threshold: number;
  flush: number;
  brotli: { flush: number };
}) => (request: IncomingMessage, response: ServerResponse, next: () => void) => void;
const compress = compression({
  threshold: 0,
  flush: constants.Z_SYNC_FLUSH,
  brotli: { flush: constants.BROTLI_OPERATION_FLUSH },
});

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
  ".mp3": "audio/mpeg",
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

function contentSecurityPolicy(frameAncestors: "'none'" | "'self'"): string {
  return `frame-ancestors ${frameAncestors}; base-uri 'self'; object-src 'none'`;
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
  const files = new Map<string, string>();
  const directory = resolve(clientDirectory);
  for (const item of await readdir(directory, { recursive: true, withFileTypes: true })) {
    const path = join(item.parentPath, item.name);
    const name = relative(directory, path);
    if (item.isFile() && !name.split("/").some((part) => part.startsWith("."))) {
      files.set(`/${name}`, path);
    }
  }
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
      response.setHeader("Content-Type", "text/plain; charset=utf-8");
      response.setHeader("Cache-Control", "public, max-age=3600");
      response.end(
        request.method === "HEAD" ? undefined : indexable ? LIVE_ROBOTS : CLOSED_ROBOTS,
      );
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
      listener(request, response);
      return;
    }
    try {
      const metadata = await stat(file);
      const etag = `W/"${metadata.size}-${metadata.mtimeMs}"`;
      const contentType = CONTENT_TYPES[extname(file)] ?? "application/octet-stream";
      response.setHeader("Content-Type", contentType);
      response.setHeader(
        "Cache-Control",
        pathname.startsWith("/assets/")
          ? "public, max-age=31536000, immutable"
          : pathname.startsWith("/fonts/") ||
              pathname.startsWith("/images/") ||
              pathname.startsWith("/audio/")
            ? "public, max-age=604800, stale-while-revalidate=86400"
            : "public, max-age=3600",
      );
      response.setHeader("ETag", etag);
      response.setHeader("Accept-Ranges", "bytes");
      if (request.headers["if-none-match"] === etag) {
        response.writeHead(304).end();
        return;
      }
      const rangeHeader =
        typeof request.headers.range === "string" ? request.headers.range : undefined;
      let start = 0;
      let end = metadata.size - 1;
      let partial = false;
      if (rangeHeader && metadata.size > 0) {
        const match = /^bytes=(\d*)-(\d*)$/.exec(rangeHeader.trim());
        if (match && (match[1] !== "" || match[2] !== "")) {
          if (match[1] === "") {
            const suffix = Number(match[2]);
            if (suffix <= 0) {
              response
                .writeHead(416, { "Content-Range": `bytes */${metadata.size}` })
                .end();
              return;
            }
            start = Math.max(0, metadata.size - suffix);
          } else {
            start = Number(match[1]);
            end = match[2] === "" ? metadata.size - 1 : Number(match[2]);
          }
          if (start >= metadata.size || end < start) {
            response
              .writeHead(416, { "Content-Range": `bytes */${metadata.size}` })
              .end();
            return;
          }
          end = Math.min(end, metadata.size - 1);
          partial = true;
        }
      }
      const length = metadata.size === 0 ? 0 : end - start + 1;
      response.setHeader("Content-Length", length);
      if (partial) {
        response.statusCode = 206;
        response.setHeader("Content-Range", `bytes ${start}-${end}/${metadata.size}`);
      }
      if (request.method === "HEAD") {
        response.end();
        return;
      }
      const onError = (error: NodeJS.ErrnoException | null) => {
        if (error) response.destroy();
      };
      pipeline(
        partial ? createReadStream(file, { start, end }) : createReadStream(file),
        response,
        onError,
      );
    } catch {
      response.writeHead(500).end();
    }
  };
  return createServer((request, response) =>
    compress(request, response, () => handleRequest(request, response)),
  );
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
