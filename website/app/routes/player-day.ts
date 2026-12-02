import { data } from "react-router";

import { validDay } from "../lib/legend-log-data";
import type { SavedDayBattles } from "../lib/contracts";
import { normalizePlayerTag } from "../lib/player-tag";
import type { Route } from "./+types/player-day";

/** What an opened day gets: its saved battles, or null when they can't be read. */
export interface DayBattlesResponse {
  battles: SavedDayBattles | null;
}

const NO_STORE = { "Cache-Control": "no-store" };

/**
 * GET /resources/players/:tag/days/:day: one Legend day's saved attacks and
 * defenses, which an ended Season's day list loads when that day opens.
 */
export async function loader({ params }: Route.LoaderArgs) {
  const tag = normalizePlayerTag(params.tag);
  const day = validDay(params.day);
  // Returned, not thrown: the open day says so itself, never the page's error.
  if (!tag || !day)
    return data<DayBattlesResponse>(
      { battles: null },
      { status: 400, headers: NO_STORE },
    );
  const { getPlayerDay } = await import("../services/players.server");
  const battles = await getPlayerDay(tag, day).catch(() => null);
  return data<DayBattlesResponse>({ battles }, { headers: NO_STORE });
}
