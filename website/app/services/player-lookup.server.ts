import type { PlayerLookup } from "../lib/contracts";
import { allowPublicRefresh } from "../server/abuse.server";
import { PythonApiError } from "./python-response.server";
import { requestJson } from "./python-transport.server";

export async function getPlayerLookup(tag: string): Promise<PlayerLookup> {
  return lookupRequest(tag, "GET");
}

export async function startPlayerLookup(
  identity: string | undefined,
  tag: string,
): Promise<PlayerLookup> {
  if (!identity) {
    throw new PythonApiError(503, { error: "service_unavailable" });
  }
  if (!allowPublicRefresh(identity)) {
    throw new PythonApiError(429, { error: "rate_limited", retry_after_seconds: 60 });
  }
  return lookupRequest(tag, "POST");
}

async function lookupRequest(tag: string, method: "GET" | "POST"): Promise<PlayerLookup> {
  const payload = await requestJson<unknown>(
    `/v1/players/${encodeURIComponent(tag)}/lookup`,
    {
      method: method,
      requestId: method === "POST" ? globalThis.crypto.randomUUID() : undefined,
    },
  );
  return mapPlayerLookup(payload, tag);
}

export function mapPlayerLookup(value: unknown, tag: string): PlayerLookup {
  const payload = value as PlayerLookup | undefined;
  if (
    payload?.tag !== tag ||
    ![
      "unknown",
      "checking",
      "tracking",
      "not_found",
      "not_in_legend",
      "uncertain",
      "failed",
    ].includes(payload.state) ||
    !(
      payload.reason === undefined ||
      [
        "pending",
        "no_legend_battles",
        "season_unconfirmed",
        "unknown_tier",
        "profile_rejected",
      ].includes(payload.reason)
    ) ||
    !(
      payload.profile === undefined ||
      (typeof payload.profile?.name === "string" &&
        (payload.profile.clan === null || typeof payload.profile.clan === "string") &&
        (payload.profile.clan_tag == null ||
          typeof payload.profile.clan_tag === "string") &&
        Number.isInteger(payload.profile.trophies) &&
        ["undefined", "string"].includes(typeof payload.profile.league))
    )
  ) {
    throw new PythonApiError(502, { error: "malformed" });
  }
  return payload;
}
