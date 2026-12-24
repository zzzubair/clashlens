import { getPastSeasons, mapPastSeasons } from "./past-seasons.server";
import { getPlayerLookup, mapPlayerLookup } from "./player-lookup.server";
import { mapPlayerPage, mapPlayerSeasons } from "./player-response.server";
import { getPlayer, getPlayerSeasons } from "./players.server";
import { isRecord, PythonApiError } from "./python-response.server";
import { requestJson } from "./python-transport.server";

export function readPlayerView(tag: string) {
  const view = requestView(tag);
  const part = async <T>(
    name: string,
    map: (payload: unknown) => T,
    alone: (tag: string) => Promise<T>,
  ): Promise<T> => {
    const parts = await view;
    if (parts === null) return alone(tag);
    if (parts[name] === null)
      throw new PythonApiError(404, { error: "player_not_found" });
    return map(parts[name]);
  };
  return {
    player: () => part("player", (value) => mapPlayerPage(value, true, false), getPlayer),
    seasons: () => part("seasons", mapPlayerSeasons, getPlayerSeasons),
    lookup: () => part("lookup", (value) => mapPlayerLookup(value, tag), getPlayerLookup),
    pastSeasons: () =>
      part("past_seasons", (value) => mapPastSeasons(value, tag), getPastSeasons),
  };
}

async function requestView(tag: string): Promise<Record<string, unknown> | null> {
  try {
    const payload = await requestJson<unknown>(
      `/v1/players/${encodeURIComponent(tag)}/view`,
      { method: "GET" },
    );
    return isRecord(payload) && payload.kind === "player-view" && payload.tag === tag
      ? payload
      : null;
  } catch (cause) {
    if (
      cause instanceof PythonApiError &&
      isRecord(cause.payload) &&
      cause.payload.error === "timeout"
    )
      throw cause;
    return null;
  }
}
