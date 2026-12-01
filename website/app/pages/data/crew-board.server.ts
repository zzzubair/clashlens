import { data } from "react-router";
import { boardFromSlug, crewPeriod } from "../../lib/crew-contracts";
import type { Route } from "../+types/crew-board";

const NO_STORE = { "Cache-Control": "no-store" };

/** GET /crews/:crewId/boards/:board — one crew board in full, and who is not on it. */
export async function loader({ request, params }: Route.LoaderArgs) {
  const board = boardFromSlug(params.board);
  if (board === null) throw data(null, { status: 404 });
  const period = crewPeriod(new URL(request.url).searchParams.get("period"));
  const { loadCrewPage } = await import("../../services/crews.server");
  const page = await loadCrewPage(request, params.crewId, period);
  return data(
    { ...page, board, period },
    { status: page.error ? 503 : 200, headers: NO_STORE },
  );
}

export function headers() {
  return NO_STORE;
}
