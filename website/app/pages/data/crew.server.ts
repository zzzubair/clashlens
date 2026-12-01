import { data } from "react-router";
import { crewPeriod, type InviteLink } from "../../lib/crew-contracts";
import type { Route } from "../+types/crew";

const NO_STORE = { "Cache-Control": "no-store" };

/**
 * GET /crews/:crewId — one crew's boards and accounts, for anyone. Only its
 * members see Invite, Members and Edit; `?saved=joined`, after an invite, tells a
 * member they joined. `?board=` picks the board a phone shows, and whether
 * defenders read best or worst first.
 */
export async function loader({ request, params }: Route.LoaderArgs) {
  const period = crewPeriod(new URL(request.url).searchParams.get("period"));
  const { loadCrewPage } = await import("../../services/crews.server");
  const page = await loadCrewPage(request, params.crewId, period);
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  return data(
    { ...page, period, idempotencyKey: freshIdempotencyKey() },
    { status: page.error ? 503 : 200, headers: NO_STORE },
  );
}

/** POST /crews/:crewId — Invite: the clasher's live link, or a new one. */
export async function action({ request, params }: Route.ActionArgs) {
  const { crewFormAction, makeInvite } = await import("../../services/crews.server");
  const { getWebsiteConfig } = await import("../../server/config.server");
  return crewFormAction(
    request,
    params.crewId,
    ["invite"],
    async ({ identity, crewId, fields, key }) => {
      const fresh = fields["new"] === "1";
      const made = await makeInvite(identity, crewId, fresh, key(fresh ? "new" : "same"));
      const link = new URL(`/crews/join/${made.code}`, getWebsiteConfig().publicOrigin);
      const invite: InviteLink = { ...made, link: link.href };
      return { invite };
    },
  );
}

export function headers() {
  return NO_STORE;
}
