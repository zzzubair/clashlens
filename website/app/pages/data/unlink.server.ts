import { data, redirect } from "react-router";
import type { VerifiedPlayer } from "../../lib/account-contracts";
import { normalizePlayerTag } from "../../lib/player-tag";
import type { HandOverCrew } from "../../services/unlink-player.server";
import type { Route } from "../+types/unlink";

const NO_STORE = { "Cache-Control": "no-store" };

const SETTINGS = "/account/settings";

export interface UnlinkPlayerLoaderData {
  player: VerifiedPlayer;
  /** The player /stats uses instead when this default player is unlinked. */
  nextDefault: VerifiedPlayer | null;
  /** Crews the Clasher owns where this is their only player. */
  handOver: HandOverCrew[];
  idempotencyKey: string;
}

/**
 * GET /account/players/:tag/unlink — say what unlinking one of the
 * Clasher's own players changes and what stays before they confirm it, or
 * which crews they hand over first. A player that is not theirs goes back to
 * Settings.
 */
export async function loader({ request, params }: Route.LoaderArgs) {
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const tag = normalizePlayerTag(params.tag ?? "");
  const { createPythonClient } = await import("../../services/python.server");
  const { listCrews } = await import("../../services/crews.server");
  const { isCrewsEnabled } = await import("../../server/config.server");
  let read;
  try {
    read = await Promise.all([
      createPythonClient(identity).getAccountSummary(),
      isCrewsEnabled() ? listCrews(identity) : null,
    ]);
  } catch (cause) {
    const { isAccountNotFoundError } = await import("../../server/actions.server");
    if (isAccountNotFoundError(cause)) throw redirect("/account/setup");
    throw cause;
  }
  const [summary, crews] = read;
  const player = summary.verifiedPlayers.find((linked) => linked.tag === tag);
  if (player === undefined) throw redirect(SETTINGS, { headers: NO_STORE });
  const handOver = (crews?.crews ?? [])
    .filter(
      (crew) =>
        crew.role === "owner" && crew.myTags.length === 1 && crew.myTags[0] === tag,
    )
    .map(({ crewId, name }) => ({ crewId, name }));
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  return data<UnlinkPlayerLoaderData>(
    {
      player,
      nextDefault:
        summary.defaultPlayer === player.tag
          ? (summary.verifiedPlayers.find(
              (linked) => linked.tag === summary.nextDefaultPlayer,
            ) ?? null)
          : null,
      handOver,
      idempotencyKey: freshIdempotencyKey(),
    },
    { headers: NO_STORE },
  );
}

/** POST /account/players/:tag/unlink — unlink it, then back to Settings, or
 * say which crews to hand over first. */
export async function action({ request, params }: Route.ActionArgs) {
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const actions = await import("../../server/actions.server");
  const { getWebsiteConfig } = await import("../../server/config.server");
  if (!actions.isSameOrigin(request, getWebsiteConfig().publicOrigin)) {
    return new Response(null, { status: 403, headers: NO_STORE });
  }
  const form = await actions.parseBoundedFormData(request);
  const idempotencyKey = form?.["idempotencyKey"] ?? "";
  const tag = normalizePlayerTag(params.tag ?? "");
  if (form === null || !actions.isIdempotencyKey(idempotencyKey) || tag === null) {
    return new Response(null, { status: 400, headers: NO_STORE });
  }
  const { unlinkPlayer } = await import("../../services/unlink-player.server");
  let handOver;
  try {
    handOver = await unlinkPlayer(identity, tag, idempotencyKey);
  } catch (cause) {
    if ((cause as { status?: number }).status === 404) {
      throw redirect(SETTINGS, { headers: NO_STORE });
    }
    // A fresh key, so trying again is a new request.
    return data({ idempotencyKey: actions.freshIdempotencyKey() }, { status: 503 });
  }
  if (handOver.length > 0) return data({ handOver }, { status: 409 });
  return redirect(`${SETTINGS}?saved=unlinked&tag=${encodeURIComponent(tag)}`, {
    headers: NO_STORE,
  });
}

export function headers() {
  return NO_STORE;
}
