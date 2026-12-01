import type { DashboardLoaderData, DashboardActionData } from "../../lib/dashboard-data";
import { data, redirect } from "react-router";
import { getTrackedLeaderboard } from "../../services/leaderboard.server";
import { getPlayer } from "../../services/players.server";
import { getPublicUser } from "../../services/public-user.server";
import { FRONT_PAGE_PLAYERS } from "../../components/FrontPage";
import type { LinkedPlayerCard } from "../../lib/account-contracts";
import type { Calendar, WebsiteErrorResponse } from "../../lib/contracts";
import {
  ACCOUNT_CARDS,
  CARD_IDS,
  VIEW_AS_PARAM,
  parsePostedSettings,
  readSettings,
  serializeSettings,
  shownCards,
} from "../../lib/dashboard";
import type { CardReads } from "../../lib/dashboard-cards";
import { normalizePlayerTag } from "../../lib/player-tag";
import type { Route } from "../+types/home";

// Never kept by Cloudflare or any other shared cache: View as above all.
const NO_STORE = { "Cache-Control": "private, no-store" };

// Cards read within this go out with the page; slower ones stream in.
const CARD_WAIT_MS = 250;

/**
 * GET / — the signed-in user's Legend dashboard. Anyone else, and everyone
 * while CLASHLENS_DASHBOARD_ENABLED is off, gets the front page: the
 * Dashboard preview (when on), search, Rankings, Analytics and the top
 * players. An old `/?q=` search link opens the search page. The page
 * answers once the account and its linked players are read; each card's
 * data follows as it arrives. `?cards=goal,cutoffs` reads only those cards,
 * for a card whose settings were just saved; `&board=wait` waits a few
 * seconds for the shared board, for Legend day or Bases read before it.
 * `?view_as=` shows the site owner, and only the owner, any player's cards,
 * read only, in the owner's own layout (see view-as.server). A plain `/`
 * opens the owner's pinned player that way, if one is pinned; `?mine=1`
 * keeps the owner's own dashboard.
 */
export async function loader({ request }: Route.LoaderArgs) {
  const query = new URL(request.url).searchParams;
  if (query.has("q")) {
    throw redirect(`/search?${new URLSearchParams({ q: query.get("q") ?? "" })}`);
  }
  const { getWebsiteConfig, isDashboardEnabled } =
    await import("../../server/config.server");
  const { readLoginIdentity, freshIdempotencyKey, isAccountNotFoundError } =
    await import("../../server/actions.server");
  let config;
  try {
    config = getWebsiteConfig();
  } catch {
    return frontPage(false);
  }
  const identity =
    config.loginEnabled && isDashboardEnabled()
      ? await readLoginIdentity(request, config).catch(() => null)
      : null;
  if (identity === null) return frontPage(config.loginEnabled);
  const { createPythonClient } = await import("../../services/python.server");
  const client = createPythonClient(identity);
  let account;
  try {
    account = await client.getAccount();
  } catch (cause) {
    // Signed in with Google or Discord but no account made yet.
    if (isAccountNotFoundError(cause)) return frontPage(config.loginEnabled);
    const { safeWebsiteError } = await import("../../server/errors.server");
    return data<DashboardLoaderData>(
      { kind: "error", error: safeWebsiteError(cause) },
      { status: 503, headers: NO_STORE },
    );
  }

  // Asked on every signed-in load, whatever the address says, alongside the
  // linked players: a non-owner's page is the same with or without view_as.
  const { readViewAs } = await import("../../server/view-as.server");
  const access = readViewAs(identity, query.get(VIEW_AS_PARAM));
  let players: LinkedPlayerCard[] = [];
  let playersUnavailable = false;
  let playersCalendar: Calendar | null = null;
  try {
    const publicUser = await getPublicUser(account.username);
    players = publicUser.verifiedPlayers;
    playersCalendar = publicUser.calendar;
  } catch {
    playersUnavailable = true;
  }
  const owner = await access;
  // The owner's pinned player opens through the View as address, so every
  // View as rule applies to it, on a plain load only: the owner's own tabs,
  // card reads and My dashboard all carry something in their address.
  if (
    owner.owner &&
    owner.pinned !== null &&
    [...query.keys()].every((key) => key === "_routes")
  ) {
    throw redirect(`/?${new URLSearchParams({ [VIEW_AS_PARAM]: owner.pinned })}`, {
      headers: NO_STORE,
    });
  }
  const viewing = owner.owner && query.has(VIEW_AS_PARAM) ? owner.player : undefined;
  if (viewing !== undefined && owner.owner) {
    players = viewing === null ? [] : [viewing];
    playersCalendar = owner.calendar;
    playersUnavailable = false;
  }

  const ownSettings = readSettings(account.preferences.dashboard);
  // View as opens on the default layout, never the owner's own.
  const settings =
    viewing === undefined ? ownSettings : { ...ownSettings, layout: "default" as const };
  const requested = normalizePlayerTag(query.get("player") ?? "");
  const only = query.get("cards")?.split(",");
  const selected =
    viewing !== undefined
      ? viewing
      : (players.find((player) => player.tag === requested) ??
        players.find((player) => player.state === "tracking") ??
        players[0] ??
        null);

  let cards: CardReads = {};
  if (selected?.state === "tracking") {
    const { readCards, settleWithin } = await import("../../services/dashboard.server");
    cards = await settleWithin(
      readCards(
        (only
          ? CARD_IDS.filter((card) => only.includes(card))
          : shownCards(settings.layout)
        ).filter((card) => viewing === undefined || !ACCOUNT_CARDS.includes(card)),
        {
          client,
          selected,
          settings,
          waitForBoard: query.get("board") === "wait",
        },
        identity,
      ),
      CARD_WAIT_MS,
    );
  }

  // An account that left Legend I keeps this Season's Legend I part, read-only.
  const leftPlayer =
    selected?.state === "not_in_legend" && selected.leftLegendI
      ? await getPlayer(selected.tag).catch(() => null)
      : null;

  const saved = query.get("saved");
  const idempotencyKey = freshIdempotencyKey();
  return data<DashboardLoaderData>(
    {
      kind: "signed-in",
      players,
      playersUnavailable,
      selectedTag: selected?.tag ?? null,
      settings,
      cards,
      // The earliest Reset among the reads shown: each was read for its own
      // Legend day, and the page must not show any of them past theirs.
      dayEndsMs: (() => {
        const ends: number[] = [];
        for (const value of Object.values(cards)) {
          if (!value || value instanceof Promise) continue;
          if ("calendar" in value && value.calendar)
            ends.push(Date.parse(value.calendar.day_end));
          else if ("dayEndMs" in value && typeof value.dayEndMs === "number")
            ends.push(value.dayEndMs);
          else if ("day" in value && value.day) ends.push(value.day.dayEndMs);
        }
        if (leftPlayer) ends.push(Date.parse(leftPlayer.calendar.day_end));
        if (playersCalendar) ends.push(Date.parse(playersCalendar.day_end));
        return Math.min(Number.POSITIVE_INFINITY, ...ends);
      })(),
      leftPlayer,
      idempotencyKey,
      canViewAs: owner.owner,
      viewAs:
        viewing === undefined
          ? null
          : viewing === null
            ? "not-found"
            : { tag: viewing.tag, name: viewing.name },
      ownerChoices: owner.owner
        ? {
            pinned: owner.pinned,
            follow: owner.follow,
            saved: saved === "saved" || saved === "failed" ? saved : null,
            discord: account.providers.includes("discord"),
            idempotencyKey,
          }
        : null,
    },
    { headers: NO_STORE },
  );
}

/** The front page, with the top players when the private API answers. */
async function frontPage(loginAvailable: boolean) {
  const { isDashboardEnabled } = await import("../../server/config.server");
  let leaderboard = null;
  let error: WebsiteErrorResponse | null = null;
  try {
    leaderboard = await getTrackedLeaderboard(FRONT_PAGE_PLAYERS, "live");
  } catch (cause) {
    const { safeWebsiteError } = await import("../../server/errors.server");
    error = safeWebsiteError(cause);
  }
  return data<DashboardLoaderData>(
    {
      kind: "signed-out",
      loginAvailable,
      dashboardEnabled: isDashboardEnabled(),
      leaderboard,
      error,
    },
    { headers: NO_STORE },
  );
}

/**
 * POST / — save the dashboard settings into the account's
 * preferences box, keeping every other preference as it was.
 */
export async function action({ request }: Route.ActionArgs) {
  const { isDashboardEnabled } = await import("../../server/config.server");
  if (!isDashboardEnabled()) throw data(null, { status: 404 });
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const actions = await import("../../server/actions.server");
  const { getWebsiteConfig } = await import("../../server/config.server");
  const fail = (status: number, error: string) =>
    data<DashboardActionData>(
      {
        saved: false,
        error,
        idempotencyKey: actions.freshIdempotencyKey(),
        settings: null,
      },
      { status, headers: NO_STORE },
    );

  if (!actions.isSameOrigin(request, getWebsiteConfig().publicOrigin)) {
    return fail(403, "This page is out of date. Reload and try again.");
  }
  const form = await actions.parseBoundedFormData(request);
  const idempotencyKey = form?.["idempotencyKey"] ?? "";
  if (form === null || !actions.isIdempotencyKey(idempotencyKey)) {
    return fail(400, "Your dashboard could not be read.");
  }
  let posted: unknown;
  try {
    posted = JSON.parse(form["settings"] ?? "");
  } catch {
    return fail(400, "Your dashboard could not be read.");
  }
  const settings = parsePostedSettings(posted);
  if (settings === null) return fail(400, "Your dashboard could not be read.");

  const stored = serializeSettings(settings);
  try {
    const { createPythonClient } = await import("../../services/python.server");
    const client = createPythonClient(identity);
    const account = await client.getAccount();
    const preferences = { ...account.preferences, dashboard: stored };
    if (new TextEncoder().encode(JSON.stringify(preferences)).byteLength > 4096) {
      return fail(413, "Your settings are too large to save.");
    }
    await client.updateAccount(
      { username: account.username, displayName: account.displayName, preferences },
      idempotencyKey,
    );
  } catch (cause) {
    if (actions.isAccountNotFoundError(cause)) throw redirect("/account/setup");
    return fail(503, "Your dashboard could not be saved. Try again.");
  }
  return data<DashboardActionData>(
    {
      saved: true,
      error: null,
      idempotencyKey: actions.freshIdempotencyKey(),
      // As the next load reads them back.
      settings: readSettings(stored),
    },
    { headers: NO_STORE },
  );
}

export function headers() {
  return NO_STORE;
}
