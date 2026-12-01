import { data, redirect } from "react-router";
import { getPublicUser } from "../../services/public-user.server";
import type { PublicUser } from "../../lib/account-contracts";
import { normalizeUsername } from "../../lib/account-validation";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import type { SeasonDay } from "../../lib/dashboard-cards";
import type { PublicUserDays } from "../../services/public-user-days.server";
import type { Route } from "../+types/profile";

const NO_STORE = { "Cache-Control": "no-store" };

export interface UserLoaderData {
  user: PublicUser | null;
  notFound: boolean;
  error: WebsiteErrorResponse | null;
  /** Only for the signed-in owner of this profile, null for everyone else. */
  owner: OwnerTools | null;
  /** Each linked player's rank at the last Reset and Season, by tag, from
   *  one read of every linked player, streamed in after their cards; none
   *  when it could not be read. */
  days?: Promise<Record<string, LinkedDay>>;
}

/** What a linked player's card draws from their player page. */
export interface LinkedDay {
  /** The place on the last Reset's Daily board. */
  resetRank: number | null;
  /** The Season heat map, as the player page's Season summary draws it. */
  season: { dayCount: number; start: number; today: number; days: SeasonDay[] } | null;
}

/** The status line on each of the owner's tools; null when it could not be read. */
export interface OwnerTools {
  alerts: string | null;
  overlay: string | null;
}

/**
 * GET /users/:username — the public user page from the anonymous Python
 * client. Only the canonical username, display name, and verified player
 * links are shown; Google identity, groups, preferences, and
 * internal IDs never appear. The signed-in owner also gets the status of
 * their Discord alerts and Stream overlay.
 */
export async function loader({ params, request }: Route.LoaderArgs) {
  const rawUsername = params.username ?? "";
  const username = normalizeUsername(rawUsername);
  if (username === null) {
    return data<UserLoaderData>(
      { user: null, notFound: true, error: null, owner: null },
      { status: 404, headers: NO_STORE },
    );
  }
  if (username !== rawUsername) {
    throw redirect(`/users/${encodeURIComponent(username)}`);
  }
  try {
    const [user, owner] = await Promise.all([
      getPublicUser(username),
      ownerTools(request, username),
    ]);
    // Not awaited: the cards show their numbers at once, and their Reset
    // moves and heat maps follow.
    const days =
      user.verifiedPlayers.length === 0
        ? Promise.resolve({})
        : import("../../services/public-user-days.server")
            .then((api) => api.getPublicUserDays(username))
            .then((read) => linkedDays(read))
            .catch(() => ({}));
    return data<UserLoaderData>(
      { user, notFound: false, error: null, owner, days },
      { headers: NO_STORE },
    );
  } catch (cause) {
    const { safeWebsiteError } = await import("../../server/errors.server");
    const error = safeWebsiteError(cause);
    if (error.error.code === "missing") {
      return data<UserLoaderData>(
        { user: null, notFound: true, error: null, owner: null },
        { status: 404, headers: NO_STORE },
      );
    }
    return data<UserLoaderData>(
      { user: null, notFound: false, error, owner: null },
      { status: 422, headers: NO_STORE },
    );
  }
}

/**
 * Each linked player's rank at the last Reset and Season heat map, from one
 * read of every linked player's place and saved days this Season. The heat
 * map colours the days the player page's Season summary does: those its log
 * shows, without a partial Season's stretches outside Legend I.
 */
function linkedDays(read: PublicUserDays): Record<string, LinkedDay> {
  const seasonStart = Date.parse(read.seasonStart);
  const today = read.calendar.day_number;
  return Object.fromEntries(
    read.players.map((player) => {
      const days = player.heatmapDayNumbers
        .map((number) => player.days.find((day) => day.day === number)!)
        .map((kept): SeasonDay => ({
          kind: kept.kind,
          attackSlots: null,
          maximumAttackGain: null,
          day: kept.day,
          attacks: kept.attacks,
          defenses: kept.defenses,
          offense: null,
          defense: null,
          net: kept.trophyChange,
          triples: null,
          held: null,
          endTrophies: null,
          rank: null,
          hits: null,
        }));
      return [
        player.tag,
        {
          resetRank: player.resetRank,
          season:
            days.length > 0
              ? { dayCount: read.calendar.day_count, start: seasonStart, today, days }
              : null,
        },
      ];
    }),
  );
}

/** The owner's tool statuses, or null when the visitor is anyone else. */
async function ownerTools(
  request: Request,
  username: string,
): Promise<OwnerTools | null> {
  try {
    const { getWebsiteConfig } = await import("../../server/config.server");
    const actions = await import("../../server/actions.server");
    const identity = await actions.readLoginIdentity(request, getWebsiteConfig());
    if (identity === null) return null;
    const { createPythonClient } = await import("../../services/python.server");
    const account = await createPythonClient(identity).getAccount();
    if (account.username !== username) return null;
    const connected = account.providers.includes("discord");
    const { getAttackAlerts } = await import("../../services/discord-alerts.server");
    const { getOverlay } = await import("../../services/obs-overlay.server");
    const [alerts, overlay] = await Promise.all([
      connected ? getAttackAlerts(identity).catch(() => null) : null,
      getOverlay(identity).catch(() => null),
    ]);
    const on = alerts?.players.filter((player) => player.on).length;
    const total = alerts?.players.length ?? 0;
    const shown = overlay?.players.find((player) => player.tag === overlay.tag);
    return {
      alerts: !connected
        ? "Discord not connected"
        : alerts === null
          ? null
          : !on
            ? "Off"
            : total === 1
              ? "On"
              : `On for ${on} of ${total} players`,
      overlay:
        overlay === null
          ? null
          : overlay.tag === null
            ? "Not set up"
            : `Showing ${shown?.name ?? overlay.tag}`,
    };
  } catch {
    return null;
  }
}

export function headers() {
  return NO_STORE;
}
