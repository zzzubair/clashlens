import type {
  DashboardActionData,
  DashboardLoaderData,
  DashboardPreview,
} from "../lib/dashboard-data";
import { Suspense, useEffect, useRef, useState } from "react";
import type { ShouldRevalidateFunctionArgs } from "react-router";
import {
  Await,
  Link,
  data,
  redirect,
  useFetcher,
  useLoaderData,
  useNavigation,
  useRevalidator,
  useRouteLoaderData,
  useSearchParams,
} from "react-router";
import { BattleStatistics } from "../components/BattleStatistics";
import { getTrackedLeaderboard } from "../services/leaderboard.server";
import { getPlayer, getPlayerSeasons } from "../services/players.server";
import { getPublicUser } from "../services/public-user.server";

import { Dashboard } from "../components/DashboardGrid";
import { DashboardIcon } from "../components/DashboardIcon";
import { ErrorNotice } from "../components/ErrorNotice";
import { FRONT_PAGE_PLAYERS, FrontPage } from "../components/FrontPage";
import { DashboardHero } from "../components/DashboardHero";
import { DashboardPicker } from "../components/DashboardToday";
import { HomeA } from "../components/HomeA";
import { SeasonDaysBoard } from "../components/SeasonDaysBoard";
import { SeasonStory } from "../components/SeasonStory";
import { ViewAsBar, ViewAsForm } from "../components/ViewAs";
import { WrappedLink } from "../components/WrappedLink";
import type { LinkedPlayerCard } from "../lib/account-contracts";
import type { RootLoaderData } from "../lib/root-data";
import { publicPageMeta } from "../lib/blog";
import type { Calendar, PlayerPage, WebsiteErrorResponse } from "../lib/contracts";
import type { DashboardSettings } from "../lib/dashboard";
import {
  ACCOUNT_CARDS,
  CARD_IDS,
  VIEW_AS_PARAM,
  isDashboardSave,
  parsePostedSettings,
  readSettings,
  serializeSettings,
  shownCards,
} from "../lib/dashboard";
import type { CardReads, SeasonData } from "../lib/dashboard-cards";
import { retryShownPage } from "../lib/keep-page";
import { leftDate, leftLine, type LeftLegendI } from "../lib/left-legend";
import { LOOKUP_MESSAGES } from "../lib/player-lookup-text";
import { canonicalPlayerPath, normalizePlayerTag } from "../lib/player-tag";
import type { Route } from "./+types/dashboard";
import "../dashboard.css";
import "../dashboard-cards.css";
import "../dashboard-day.css";
import "../dashboard-bases.css";
import "../dashboard-clock.css";
import "../dashboard-armies.css";
import "../front-page.css";
import "../player.css";
import "../view-as.css";
import "../look-home.css";
import "../look-dashboard.css";
import "../look-today.css";

// Never kept by Cloudflare or any other shared cache: View as above all.
const NO_STORE = { "Cache-Control": "private, no-store" };
// Cards read within this go out with the page; slower ones stream in.
const CARD_WAIT_MS = 250;

export function meta({ loaderData, matches }: Route.MetaArgs) {
  return loaderData?.kind === "signed-out"
    ? publicPageMeta(matches, {
        path: "/",
        title: "Clash of Clans Legend League tracker",
        description:
          "Legend League results, rankings and armies for all Legend I Players.",
      })
    : [{ title: "Dashboard · Clash Lens" }];
}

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
  const {
    getWebsiteConfig,
    isDashboardEnabled,
    isNewLookEnabled,
    isSeasonWrappedEnabled,
  } = await import("../server/config.server");
  const { readLoginIdentity, freshIdempotencyKey, isAccountNotFoundError } =
    await import("../server/actions.server");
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
  const { createPythonClient } = await import("../services/python.server");
  const client = createPythonClient(identity);
  let account;
  try {
    account = await client.getAccount();
  } catch (cause) {
    // Signed in with Google or Discord but no account made yet.
    if (isAccountNotFoundError(cause)) return frontPage(config.loginEnabled);
    const { safeWebsiteError } = await import("../server/errors.server");
    return data<DashboardLoaderData>(
      { kind: "error", error: safeWebsiteError(cause) },
      { status: 503, headers: NO_STORE },
    );
  }

  // Asked on every signed-in load, whatever the address says, alongside the
  // linked players: a non-owner's page is the same with or without view_as.
  const { readViewAs } = await import("../server/view-as.server");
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

  const preview = dashboardPreview(request, isNewLookEnabled());
  const wrapped =
    selected && !only && isSeasonWrappedEnabled()
      ? { seasons: getPlayerSeasons(selected.tag).catch(() => null), atMs: Date.now() }
      : null;
  let cards: CardReads = {};
  if (selected?.state === "tracking") {
    const { readCards, settleWithin } = await import("../services/dashboard.server");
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
          sample: preview?.day === "sample",
          goalLine: preview?.layout === "today",
          seasons: wrapped?.seasons,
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
      preview,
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
      wrapped,
    },
    { headers: NO_STORE },
  );
}

function dashboardPreview(request: Request, newLook: boolean): DashboardPreview | null {
  if (!newLook) return null;
  const cookie = (name: string) =>
    new RegExp(`(?:^|;\\s*)${name}=(\\w+)`).exec(
      request.headers.get("Cookie") ?? "",
    )?.[1];
  return {
    layout: cookie("cl-dash") === "current" ? "current" : "today",
    day: cookie("cl-day") === "sample" ? "sample" : "live",
  };
}

/** The front page, with the top players when the private API answers. */
async function frontPage(loginAvailable: boolean) {
  const { isDashboardEnabled } = await import("../server/config.server");
  let leaderboard = null;
  let error: WebsiteErrorResponse | null = null;
  try {
    leaderboard = await getTrackedLeaderboard(FRONT_PAGE_PLAYERS, "live");
  } catch (cause) {
    const { safeWebsiteError } = await import("../server/errors.server");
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
  const { isDashboardEnabled } = await import("../server/config.server");
  if (!isDashboardEnabled()) throw data(null, { status: 404 });
  const { requireLogin } = await import("../server/auth-guard.server");
  const identity = await requireLogin(request);
  const actions = await import("../server/actions.server");
  const { getWebsiteConfig } = await import("../server/config.server");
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
    const { createPythonClient } = await import("../services/python.server");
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

/**
 * Reload the cards for another account, whatever else happened, such as a
 * save landing during the switch, failed or not. A save's answer carries
 * the settings as saved, and the page reads only the cards they change.
 * The same address again, such as the front page's reread at a Season's
 * end, reads again.
 */
export function shouldRevalidate({
  currentUrl,
  nextUrl,
  formMethod,
  formAction,
  defaultShouldRevalidate,
}: ShouldRevalidateFunctionArgs) {
  for (const name of ["player", VIEW_AS_PARAM])
    if (currentUrl.searchParams.get(name) !== nextUrl.searchParams.get(name)) return true;
  if (isDashboardSave(formMethod, formAction)) return false;
  if (
    formMethod ||
    currentUrl.pathname !== nextUrl.pathname ||
    currentUrl.href === nextUrl.href
  ) {
    return defaultShouldRevalidate;
  }
  return false;
}

/** The linked player a switch is loading, before its answer arrives. */
function switchingTo(
  navigation: ReturnType<typeof useNavigation>,
  players: LinkedPlayerCard[],
) {
  const next = navigation.location;
  if (navigation.state !== "loading" || next?.pathname !== "/") return null;
  const tag = normalizePlayerTag(new URLSearchParams(next.search).get("player") ?? "");
  return players.find((player) => player.tag === tag) ?? null;
}

function accountLine(player: LinkedPlayerCard): string {
  if (player.state === "not_in_legend")
    return player.leftLegendI
      ? `Left Legend I ${leftDate(player.leftLegendI)}`
      : "Not in Legend I";
  if (player.state !== "tracking") return "Not tracked yet";
  const parts = [
    player.trophies === null || player.seasonResetPending
      ? "–"
      : player.trophies.toLocaleString("en-US"),
    player.rank === null ? null : `#${player.rank.toLocaleString("en-US")}`,
  ].filter(Boolean);
  return parts.join(" · ");
}

function AccountTabs({
  players,
  selectedTag,
  dayOver,
}: {
  players: LinkedPlayerCard[];
  selectedTag: string | null;
  dayOver: boolean;
}) {
  const [searchParams] = useSearchParams();
  return (
    <nav className="dash-accounts" aria-label="Your Clash players" data-plot="open">
      <span className="dash-account-track">
        {players.map((player) => {
          const next = new URLSearchParams(searchParams);
          // Only the owner's View as reads it; nobody else's links carry it on.
          next.delete(VIEW_AS_PARAM);
          next.set("player", player.tag);
          const net =
            !dayOver && player.state === "tracking" ? (player.today?.net ?? null) : null;
          const name = player.name ?? player.tag;
          // The tab only switches the dashboard; the player page is its own
          // labelled link in the toolbar beside Customise.
          return (
            <Link
              key={player.tag}
              className="dash-account"
              to={`?${next.toString()}`}
              aria-current={player.tag === selectedTag ? "page" : undefined}
              preventScrollReset
              replace
            >
              <bdi className="dash-name" title={name}>
                {name}
              </bdi>
              <span className="dash-account-line">
                {/* A phone keeps only the net today under the name. */}
                <span className="dash-account-stats">
                  {accountLine(player)}
                  {net !== null ? " · " : null}
                </span>
                {net !== null ? (
                  <>
                    <b
                      className={net > 0 ? "positive" : net < 0 ? "negative" : undefined}
                    >
                      {net > 0 ? `+${net}` : net < 0 ? `−${Math.abs(net)}` : "0"}
                    </b>
                    {/* A phone's chip keeps the number; the word stays for screen readers. */}
                    <span className="dash-account-today"> today</span>
                  </>
                ) : null}
              </span>
            </Link>
          );
        })}
      </span>
      {/* Apart from the tabs, so it never reads as part of the last one; a
          phone shows the plus alone, still named for screen readers. */}
      <Link className="dash-account-add" to="/account/verify-player" title="Link player">
        <DashboardIcon name="plus" />{" "}
        <span className="dash-account-add-text">Link player</span>
      </Link>
    </nav>
  );
}

function LinkPlayerPrompt() {
  return (
    <section className="dash-message" aria-labelledby="dash-link-title">
      <h2 id="dash-link-title">
        <DashboardIcon name="link" /> Link your Clash player
      </h2>
      <ol className="dash-link-steps">
        <li>In Clash of Clans, open Settings → More Settings.</li>
        <li>Copy your player tag and API token.</li>
        <li>Paste both on the next page.</li>
      </ol>
      <Link className="button button-primary" to="/account/verify-player">
        Link player
      </Link>
    </section>
  );
}

export default function DashboardRoute() {
  const loaderData = useLoaderData<typeof loader>();
  const dayOver = useDayOver(
    loaderData.kind === "signed-in" ? loaderData.dayEndsMs : Number.POSITIVE_INFINITY,
    loaderData.kind === "signed-in" ? loaderData.cards : null,
  );
  const newLook = useRouteLoaderData<RootLoaderData>("root")?.newLook === true;
  if (loaderData.kind === "signed-out")
    return newLook ? <HomeA data={loaderData} /> : <FrontPage data={loaderData} />;
  if (loaderData.kind === "error") {
    return (
      <main id="main-content" tabIndex={-1} className="page-shell dash-page">
        <h1>Dashboard</h1>
        <ErrorNotice error={loaderData.error} />
        <a className="button button-primary" href="/">
          Try again
        </a>
      </main>
    );
  }
  return (
    <SignedInDashboard loaderData={loaderData} dayOver={dayOver} newLook={newLook} />
  );
}

function SignedInDashboard({
  loaderData,
  dayOver,
  newLook,
}: {
  loaderData: Extract<DashboardLoaderData, { kind: "signed-in" }>;
  dayOver: boolean;
  newLook: boolean;
}) {
  // A switch shows the new player's tab and empty cards at once, never the
  // last player's numbers under the new name.
  const switching = switchingTo(useNavigation(), loaderData.players);
  // Saves live above each player's cards, so one still lands after a switch.
  const fetcher = useFetcher<DashboardActionData>();
  const revalidator = useRevalidator();
  const [retrying, setRetrying] = useState(false);
  // Settings saved since this load; the next load reads them back.
  const [saved, setSaved] = useState<{
    from: DashboardSettings;
    settings: DashboardSettings;
  } | null>(null);
  // Each save's answer shows as soon as it is back, over the load it lands on.
  const answer = fetcher.data;
  const applied = useRef(answer);
  useEffect(() => {
    if (!answer?.settings || applied.current === answer) return;
    applied.current = answer;
    setSaved({ from: loaderData.settings, settings: answer.settings });
  }, [answer, loaderData.settings]);
  const settings =
    saved?.from === loaderData.settings ? saved.settings : loaderData.settings;
  const selectedTag = switching?.tag ?? loaderData.selectedTag;
  const selected =
    switching ??
    loaderData.players.find((player) => player.tag === loaderData.selectedTag) ??
    null;
  const viewAs = loaderData.viewAs ?? null;
  if (viewAs === "not-found")
    return (
      <main id="main-content" tabIndex={-1} className="page-shell dash-page">
        <h1 className="sr-only">Dashboard</h1>
        <ViewAsBar viewAs={viewAs} choices={loaderData.ownerChoices ?? null} />
      </main>
    );
  const tabs =
    !viewAs && loaderData.players.length > 0 ? (
      <AccountTabs
        players={loaderData.players}
        selectedTag={selectedTag}
        dayOver={dayOver}
      />
    ) : null;
  const preview = newLook ? (loaderData.preview ?? null) : null;
  const todayFirst = preview?.layout === "today";
  const hero =
    newLook && selected ? (
      <DashboardHero player={selected} dayOver={dayOver} deck={!todayFirst}>
        {tabs}
      </DashboardHero>
    ) : null;
  const story =
    selected && newLook && !dayOver
      ? (data: SeasonData) => (
          <SeasonDaysBoard
            data={data}
            now={{ trophies: selected.trophies, rank: selected.rank }}
          />
        )
      : null;
  const body = (
    <>
      {viewAs ? (
        <ViewAsBar viewAs={viewAs} choices={loaderData.ownerChoices ?? null} />
      ) : null}
      {hero ? null : tabs}
      {!viewAs && loaderData.canViewAs ? (
        <ViewAsForm pinned={loaderData.ownerChoices?.pinned ?? null} />
      ) : null}
      {loaderData.playersUnavailable ? (
        <p className="notice notice-warning" role="status">
          Your linked players could not be loaded.{" "}
          <button
            type="button"
            className="button button-secondary dash-small-button"
            disabled={retrying}
            onClick={() => {
              setRetrying(true);
              void retryShownPage(() => revalidator.revalidate()).finally(() =>
                setRetrying(false),
              );
            }}
          >
            {retrying ? "Retrying…" : "Try again"}
          </button>
        </p>
      ) : null}
      {selected && !switching && loaderData.wrapped ? (
        <Suspense fallback={null}>
          <Await resolve={loaderData.wrapped.seasons} errorElement={null}>
            {(seasons) =>
              seasons ? (
                <WrappedLink
                  tag={selected.tag}
                  seasons={seasons}
                  selectedSeason={null}
                  nowMs={loaderData.wrapped!.atMs}
                />
              ) : null
            }
          </Await>
        </Suspense>
      ) : null}
      {selected === null ? (
        loaderData.playersUnavailable ? null : (
          <LinkPlayerPrompt />
        )
      ) : selected.state === "not_in_legend" && selected.leftLegendI ? (
        <LeftLegendPanel
          selected={selected}
          left={selected.leftLegendI}
          player={switching ? null : loaderData.leftPlayer}
        />
      ) : selected.state === "not_in_legend" ? (
        <section className="dash-message" aria-live="polite">
          <h2>The dashboard covers Legend I only</h2>
          <p>Support for lower leagues is coming.</p>
        </section>
      ) : selected.state !== "tracking" ? (
        <section className="dash-message" aria-live="polite">
          <h2>{selected.name ?? selected.tag}</h2>
          <p>{LOOKUP_MESSAGES[selected.state]}</p>
        </section>
      ) : (
        <>
          {dayOver ? <NewDayNotice /> : null}
          <Dashboard
            // A card order changed in View as stays with that view alone.
            key={viewAs ? `view-as ${selected.tag}` : selected.tag}
            tag={selected.tag}
            viewAs={viewAs?.tag ?? null}
            settings={settings}
            data={switching ? null : loaderData.cards}
            dayOver={dayOver}
            idempotencyKey={loaderData.idempotencyKey}
            fetcher={fetcher}
            hide={newLook ? ["heat-map"] : []}
            today={todayFirst}
            story={story}
          />
        </>
      )}
    </>
  );
  return (
    <main
      id="main-content"
      tabIndex={-1}
      className={newLook ? "dash-page dash-a look-a" : "page-shell dash-page"}
    >
      <h1 className="sr-only">Dashboard</h1>
      {hero}
      {newLook ? (
        <div className="lk-wrap da-body">
          {body}
          {preview ? <DashboardPicker preview={preview} /> : null}
        </div>
      ) : (
        body
      )}
    </main>
  );
}

/**
 * An account that left Legend I this Season: when it left, its last Legend I
 * total, and the Season's Legend I part as the player page shows it.
 */
function LeftLegendPanel({
  selected,
  left,
  player,
}: {
  selected: LinkedPlayerCard;
  left: LeftLegendI;
  player: PlayerPage | null;
}) {
  const now = Date.now();
  return (
    <section className="dash-left player-page" aria-live="polite">
      <h2>{selected.name ?? selected.tag}</h2>
      <p>{leftLine(left)}</p>
      <p className="section-note">
        The dashboard is Legend I only, so its cards return when this account does.
      </p>
      {player ? (
        <>
          {player.seasonShape ? <SeasonStory shape={player.seasonShape} /> : null}
          <BattleStatistics player={player} now={now} />
        </>
      ) : null}
      <p>
        <Link to={canonicalPlayerPath(selected.tag)}>Open the player page</Link>
      </p>
    </section>
  );
}

/** A page left open past the Reset says so instead of showing yesterday as today. */
function NewDayNotice() {
  const [searchParams] = useSearchParams();
  return (
    <p className="notice notice-warning dash-new-day" role="status">
      A new Legend day has started.{" "}
      <Link to={`?${searchParams.toString()}`} reloadDocument>
        Reload for today's numbers
      </Link>
    </p>
  );
}

/** Whether the Legend day the page was read for has ended, checked every 30 seconds. */
function useDayOver(dayEndsMs: number, cards: CardReads | null): boolean {
  const [readEnd, setReadEnd] = useState(dayEndsMs);
  useEffect(() => {
    let active = true;
    for (const value of Object.values(cards ?? {}))
      void Promise.resolve(value).then(
        (read) => {
          if (active && read?.calendar) setReadEnd(Date.parse(read.calendar.day_end));
        },
        () => {},
      );
    return () => {
      active = false;
    };
  }, [cards]);
  dayEndsMs = Number.isFinite(dayEndsMs) ? dayEndsMs : readEnd;
  const [, setTick] = useState(0);
  const over = Date.now() >= dayEndsMs;
  useEffect(() => {
    if (over || !Number.isFinite(dayEndsMs)) return;
    const timer = window.setInterval(() => setTick((tick) => tick + 1), 30_000);
    return () => window.clearInterval(timer);
  }, [over, dayEndsMs]);
  return over;
}
