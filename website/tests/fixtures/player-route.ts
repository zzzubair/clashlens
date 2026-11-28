import { createStaticHandler } from "react-router";
import PlayerRoute, { type PlayerLoaderData } from "../../app/routes/player";
import { TAG } from "./player-route-data";
import { renderRouteMarkup } from "./static-route";

export function playerRouteData(overrides: Partial<PlayerLoaderData>): PlayerLoaderData {
  return {
    requestedTag: TAG,
    player: null,
    error: null,
    refreshStatus: null,
    refreshError: null,
    noJsIdempotencyKey: "test-idempotency-key",
    lookup: { tag: TAG, state: "tracking" },
    lookupError: null,
    seasons: [],
    selectedSeason: null,
    historical: null,
    historicalError: null,
    ...overrides,
  };
}

export async function renderPlayerRoute(
  data: PlayerLoaderData,
  search = "?season=missing",
) {
  const handler = createStaticHandler([
    { path: "/players/:tag", Component: PlayerRoute, loader: () => data },
  ]);
  const context = await handler.query(
    new Request(`https://clashlens.example/players/%232PP${search}`),
  );
  return renderRouteMarkup(handler, context, true);
}
