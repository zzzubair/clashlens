import { data } from "react-router";

import { validDay } from "../lib/legend-log-data";
import type { SavedDayBattles } from "../lib/contracts";
import { normalizePlayerTag } from "../lib/player-tag";
import type { Route } from "./+types/player-day";

export interface DayBattlesResponse {
  battles: SavedDayBattles | null;
}

const NO_STORE = { "Cache-Control": "no-store" };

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
