import { data, redirect } from "react-router";
import { normalizePlayerTag } from "../../lib/player-tag";
import type { Route } from "../+types/crew-members";

const NO_STORE = { "Cache-Control": "no-store" };

/** Each account picked to add is its own form field, named by this and its tag. */
const JOIN_FIELD = "join:";

const INTENTS = ["remove", "add", "promote", "demote", "leave"] as const;

/** GET /crews/:crewId/members — who is in the crew, and their accounts. */
export async function loader({ request, params }: Route.LoaderArgs) {
  const { loadCrew } = await import("../../services/crews.server");
  const loaded = await loadCrew(request, params.crewId, true);
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  return data(
    { ...loaded, idempotencyKey: freshIdempotencyKey() },
    { status: loaded.error ? 503 : 200, headers: NO_STORE },
  );
}

export function headers() {
  return NO_STORE;
}

/**
 * POST /crews/:crewId/members — remove your own account or kick someone
 * else's, add more of your accounts, make or remove an admin, or leave.
 * The private API checks every role and has the final say.
 */
export async function action({ request, params, context }: Route.ActionArgs) {
  const crews = await import("../../services/crews.server");
  const { clientAddressContext } = await import("../../server/client-address.server");
  return crews.crewFormAction(
    request,
    params.crewId,
    INTENTS,
    async ({ identity, crewId, intent, fields, key }) => {
      if (intent === "leave") {
        await crews.leaveCrew(identity, crewId, key(""));
        throw redirect("/crews");
      }
      if (intent === "promote" || intent === "demote") {
        const username = fields["username"] ?? "";
        const changed = await crews.changeCrewMember(
          identity,
          crewId,
          username,
          intent === "promote" ? "admin" : "member",
          key(username),
        );
        const who = changed.displayName;
        return {
          notice:
            intent === "promote"
              ? `${who} is now an admin.`
              : `${who} is no longer an admin.`,
        };
      }
      if (intent === "remove") {
        const tag = normalizePlayerTag(fields["tag"] ?? "") ?? "";
        const removed = await crews.removeCrewPlayer(identity, crewId, tag, key(tag));
        const own = fields["own"] === "1";
        // Your last account out takes you out of the crew.
        if (own && removed.leftCrew === true) throw redirect("/crews");
        return { notice: own ? `Removed ${tag}.` : `Kicked ${tag}.` };
      }
      const tags = pickedTags(fields);
      if (tags.length === 0) return { error: "Pick at least one account." };
      const added = await crews.joinCheckingAccounts(
        context?.get(clientAddressContext),
        key(tags.join(",")),
        tags.length,
        (next) => crews.addCrewPlayers(identity, crewId, tags, next),
      );
      if (!added.ok) throw added.cause;
      return {
        notice: `Added ${tags.length} ${tags.length === 1 ? "account" : "accounts"}.`,
      };
    },
  );
}

function pickedTags(fields: Record<string, string>): string[] {
  return Object.keys(fields)
    .filter((field) => field.startsWith(JOIN_FIELD))
    .map((field) => normalizePlayerTag(field.slice(JOIN_FIELD.length)))
    .filter((tag): tag is string => tag !== null);
}
