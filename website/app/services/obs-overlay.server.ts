import { createHash } from "node:crypto";

import {
  isOverlayLinkId,
  parseOverlayAccount,
  parseOverlayLink,
  parseOverlayLinkUpdate,
  parseOverlayPlayer,
  type OverlayAccount,
  type OverlayLink,
  type OverlayLinkUpdate,
  type OverlayPlayer,
  type OverlaySettings,
} from "../lib/obs-overlay";
import { type LoginIdentity } from "../server/auth.server";
import { PythonApiError, isRecord } from "./python-response.server";
import { requestJson, requestJsonRaw } from "./python-transport.server";

export async function getOverlay(identity: LoginIdentity): Promise<OverlayAccount> {
  const payload = await requestJson<unknown>("/v1/account/obs-overlay", {
    method: "GET",
    expectedKind: "obs-overlay",
    identity: identity,
  });
  const overlay = parseOverlayAccount(payload);
  if (overlay === null) throw new PythonApiError(502, { error: "malformed" });
  return overlay;
}

export async function saveOverlay(
  identity: LoginIdentity,
  tag: string | null,
  settings: OverlaySettings,
): Promise<number> {
  const payload = await requestJson<{ version: number }>("/v1/account/obs-overlay", {
    method: "POST",
    body: Buffer.from(JSON.stringify({ tag, settings }), "utf8"),
    expectedKind: "obs-overlay-saved",
    identity: identity,
  });
  return payload.version;
}

export async function newOverlayLink(
  identity: LoginIdentity,
  replaces: string,
): Promise<string> {
  const payload = await requestJson<{ link?: unknown }>("/v1/account/obs-overlay/link", {
    method: "POST",
    body: Buffer.from(JSON.stringify({ replaces }), "utf8"),
    expectedKind: "obs-overlay",
    identity: identity,
  });
  if (!isOverlayLinkId(payload.link))
    throw new PythonApiError(502, { error: "malformed" });
  return payload.link;
}

export type OverlayLinkRead =
  | { kind: "not_found" }
  | { kind: "not_modified"; etag: string | null }
  | { kind: "ok"; overlay: OverlayLink | OverlayLinkUpdate; etag: string | null };

export async function readOverlayLink(
  link: string,
  options?: { ifNoneMatch?: string | null; includeContract?: boolean },
): Promise<OverlayLinkRead> {
  const includeContract = options?.includeContract ?? true;
  const target = `/v1/overlays/${encodeURIComponent(link)}${
    includeContract ? "" : "?include_contract=0"
  }`;
  const { status, payload, etag } = await requestJsonRaw(target, {
    method: "GET",
    ifNoneMatch: options?.ifNoneMatch || undefined,
  });
  if (status === 304) return { kind: "not_modified", etag };
  if (status === 404 && isRecord(payload) && payload.error === "overlay_not_found")
    return { kind: "not_found" };
  if (!(status >= 200 && status < 300)) throw new PythonApiError(status, payload);
  const overlay = includeContract
    ? parseOverlayLink(payload)
    : parseOverlayLinkUpdate(payload);
  if (overlay === null) throw new PythonApiError(502, { error: "malformed" });
  return { kind: "ok", overlay, etag };
}

export interface OverlayPlayerSnapshot {
  player: OverlayPlayer;
  etag: string;
}

const PLAYER_CACHE_MS = 15_000;
const MAX_CACHED_PLAYERS = 2_000;
const players = new Map<string, { at: number; value: Promise<OverlayPlayerSnapshot> }>();

export function getOverlayPlayerSnapshot(tag: string): Promise<OverlayPlayerSnapshot> {
  const now = Date.now();
  const hit = players.get(tag);
  if (hit && now - hit.at < PLAYER_CACHE_MS) return hit.value;
  for (const [key, entry] of players) {
    if (now - entry.at < PLAYER_CACHE_MS) break;
    players.delete(key);
  }
  players.delete(tag);
  if (players.size >= MAX_CACHED_PLAYERS) {
    const oldest = players.keys().next().value;
    if (oldest !== undefined) players.delete(oldest);
  }
  const value = readPlayer(tag).then((player) => ({
    player,
    etag: weakEtagForJson(player),
  }));
  const entry = { at: now, value };
  players.set(tag, entry);
  value.catch(() => {
    if (players.get(tag) === entry) players.delete(tag);
  });
  return value;
}

export async function getOverlayPlayer(tag: string): Promise<OverlayPlayer> {
  return (await getOverlayPlayerSnapshot(tag)).player;
}

async function readPlayer(tag: string): Promise<OverlayPlayer> {
  const { status, payload } = await requestJsonRaw(
    `/v1/players/${encodeURIComponent(tag)}/overlay`,
    { method: "GET" },
  );
  if (status === 404) return { tag, state: "missing" };
  if (!(status >= 200 && status < 300)) throw new PythonApiError(status, payload);
  const player = parseOverlayPlayer(payload);
  if (player === null) throw new PythonApiError(502, { error: "malformed" });
  return player;
}

function weakEtagForJson(value: unknown): string {
  const digest = createHash("sha256")
    .update(JSON.stringify(value))
    .digest("base64url")
    .slice(0, 22);
  return `W/"${digest}"`;
}

function weakTag(value: string): string | null {
  let token = value.trim();
  if (token.startsWith("W/")) token = token.slice(2).trim();
  return token.length >= 2 && token.startsWith('"') && token.endsWith('"') ? token : null;
}

export function etagMatches(ifNoneMatch: string | null, etag: string): boolean {
  if (!ifNoneMatch) return false;
  const target = weakTag(etag);
  if (target === null) return false;
  for (const candidate of ifNoneMatch.split(",")) {
    const token = candidate.trim();
    if (token === "*" || weakTag(token) === target) return true;
  }
  return false;
}
