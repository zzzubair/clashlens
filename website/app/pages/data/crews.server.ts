import { data, redirect } from "react-router";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import { type CrewList } from "../../lib/crew-contracts";
import type { Route } from "../+types/crews";

const NO_STORE = { "Cache-Control": "no-store" };

/** GET /crews — the signed-in account's crews. */
export async function loader({ request }: Route.LoaderArgs) {
  const { isCrewsEnabled } = await import("../../server/config.server");
  if (!isCrewsEnabled()) throw data(null, { status: 404 });
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  try {
    const { listCrews } = await import("../../services/crews.server");
    const list: CrewList = await listCrews(identity);
    return data({ list, error: null }, { headers: NO_STORE });
  } catch (cause) {
    const { isAccountNotFoundError } = await import("../../server/actions.server");
    if (isAccountNotFoundError(cause)) {
      const { accountSetupPath } = await import("../../server/return-path.server");
      const url = new URL(request.url);
      throw redirect(accountSetupPath(url.pathname, url));
    }
    const { safeWebsiteError } = await import("../../server/errors.server");
    const error: WebsiteErrorResponse = safeWebsiteError(cause);
    return data({ list: null, error }, { status: 503, headers: NO_STORE });
  }
}

export function headers() {
  return NO_STORE;
}
