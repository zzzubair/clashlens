import { data, redirect } from "react-router";
import { isInappropriateName, normalizeGroupName } from "../../lib/account-validation";
import { MAX_CREW_SIZE, MIN_CREW_SIZE } from "../../lib/crew-contracts";
import { isCanonicalUuid } from "../../lib/validation";
import type { Route } from "../+types/crew-settings";

const NO_STORE = { "Cache-Control": "no-store" };

const INTENTS = ["rename", "resize", "revoke", "transfer", "delete"] as const;

/** GET /crews/:crewId/settings — Edit crew: name, places, links, owner. */
export async function loader({ request, params }: Route.LoaderArgs) {
  const { loadCrew } = await import("../../services/crews.server");
  const loaded = await loadCrew(request, params.crewId, false);
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  return data(
    { crew: loaded.crew, error: loaded.error, idempotencyKey: freshIdempotencyKey() },
    { status: loaded.error ? 503 : 200, headers: NO_STORE },
  );
}

export function headers() {
  return NO_STORE;
}

/**
 * POST /crews/:crewId/settings — rename, resize, turn off a link, hand over
 * or delete. The private API checks every role and has the final say.
 */
export async function action({ request, params }: Route.ActionArgs) {
  const { crewFormAction, updateCrew, revokeCrewInvite, handOverCrew, deleteCrew } =
    await import("../../services/crews.server");
  return crewFormAction(
    request,
    params.crewId,
    INTENTS,
    async ({ identity, crewId, intent, fields, key }) => {
      if (intent === "rename") {
        const raw = fields["name"] ?? "";
        const name = normalizeGroupName(raw);
        if (name === null) return { error: "Crew name must be 1–80 characters." };
        if (isInappropriateName(raw)) return { error: "Choose a different crew name." };
        await updateCrew(identity, crewId, { name }, key(name));
        return { notice: "Name saved." };
      }
      if (intent === "resize") {
        const size = Number(fields["size"]);
        if (!Number.isInteger(size) || size < MIN_CREW_SIZE || size > MAX_CREW_SIZE) {
          return {
            error: `Places must be a whole number from ${MIN_CREW_SIZE} to ${MAX_CREW_SIZE}.`,
          };
        }
        await updateCrew(identity, crewId, { size }, key(String(size)));
        return { notice: `Size saved: ${size} places.` };
      }
      if (intent === "revoke") {
        const invite = fields["invite"] ?? "";
        if (!isCanonicalUuid(invite))
          return { error: "That link is already off or expired." };
        await revokeCrewInvite(identity, crewId, invite, key(invite));
        return { notice: "Link turned off." };
      }
      if (intent === "transfer") {
        const username = fields["username"] ?? "";
        if (username === "") return { error: "Pick the new owner." };
        const handed = await handOverCrew(identity, crewId, username, key(username));
        // An owner with no places left is out of the crew once it is handed over.
        if (handed.leftCrew === true) throw redirect("/crews");
        return { notice: `@${username} owns the crew now.` };
      }
      if (fields["confirm"] !== "on")
        return { error: "Tick the box to delete the crew." };
      await deleteCrew(identity, crewId, key(""));
      throw redirect("/crews");
    },
  );
}
