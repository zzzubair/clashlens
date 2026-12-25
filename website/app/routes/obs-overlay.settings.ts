import { data } from "react-router";

import { isOverlayLinkId } from "../lib/obs-overlay";
import type { Route } from "./+types/obs-overlay.settings";

const NO_STORE = { "Cache-Control": "no-store", "Referrer-Policy": "no-referrer" };
const PRIVATE_NO_CACHE = {
  "Cache-Control": "private, no-cache",
  "Referrer-Policy": "no-referrer",
};

export async function loader({ params, request }: Route.LoaderArgs) {
  const link = params.link ?? "";
  if (!isOverlayLinkId(link))
    return data({ error: "not_found" }, { status: 404, headers: NO_STORE });
  const includeContract = request
    ? new URL(request.url).searchParams.get("include_contract") !== "0"
    : true;
  const ifNoneMatch = request?.headers.get("if-none-match") ?? null;
  const { readOverlayLink } = await import("../services/obs-overlay.server");
  try {
    const result = await readOverlayLink(link, { ifNoneMatch, includeContract });
    if (result.kind === "not_found")
      return data({ error: "not_found" }, { status: 404, headers: NO_STORE });
    const headers = {
      ...PRIVATE_NO_CACHE,
      ...(result.etag ? { ETag: result.etag } : {}),
    };
    if (result.kind === "not_modified")
      return new Response(null, { status: 304, headers });
    return data(result.overlay, { headers });
  } catch {
    return data({ error: "unavailable" }, { status: 503, headers: NO_STORE });
  }
}
