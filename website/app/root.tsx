import type { RootLoaderData } from "./lib/root-data";
import { useContext, useEffect, useRef, type MouseEvent, type ReactNode } from "react";
import { preload, preloadModule } from "react-dom";
import {
  Link,
  Links,
  Meta,
  NavLink,
  Outlet,
  Scripts,
  ScrollRestoration,
  UNSAFE_FrameworkContext,
  isRouteErrorResponse,
  useLoaderData,
  useLocation,
  useMatches,
  useNavigation,
  useRouteLoaderData,
  type LoaderFunctionArgs,
  type ShouldRevalidateFunctionArgs,
} from "react-router";

import type { Route } from "./+types/root";
import { AccountMenu } from "./components/AccountMenu";
import {
  Analytics,
  AnalyticsChoiceBanner,
  AnalyticsChoicesButton,
  useErrorEvent,
} from "./components/Analytics";
import { BackLink } from "./components/BackLink";
import { NeedsAccount, type NeedsAccountData } from "./components/NeedsAccount";
import { Land } from "./components/Land";
import { HeaderSearch } from "./components/PlayerSearch";
import { SiteMenu } from "./components/SiteMenu";
import { ThemeToggle, barColor, themeInitialization } from "./components/ThemeToggle";
import { UpdatesNotice } from "./components/UpdatesNotice";
import { isDashboardSave } from "./lib/dashboard";
import { DISCORD_INVITE_URL } from "./lib/discord";
import {
  LOGGED_OUT,
  keepPageOnLostConnection,
  usePreloadInlineAnswerCode,
  useRememberShownPage,
} from "./lib/keep-page";
import "./app.css";
import "./theme.css";
import "./site-header.css";
import "./sign-in.css";
import "./explore.css";
import "./appearance.css";
import "./header-search.css";
import "./brand.css";
import "./quiet-glass.css";
import "./account-menu.css";
import "./look.css";
import "./look-pages.css";

/**
 * Root loader for the navigation bar and the delayed-updates notice. The
 * notice reads one shared, briefly cached status from the private Python
 * service. Signed-in requests also resolve only the public account label; no
 * provider identity reaches the browser. Any missing or broken login
 * configuration falls back to logged-out.
 */
export async function loader({ request }: LoaderFunctionArgs): Promise<RootLoaderData> {
  const updateStatus = import("./server/update-status.server")
    .then(({ loadUpdateStatus }) => loadUpdateStatus())
    .catch(() => null);
  const switches = import("./server/config.server")
    .then(
      ({
        isDashboardEnabled,
        isCrewsEnabled,
        isNewLookEnabled,
        loadAnalyticsSettings,
      }) => ({
        dashboardEnabled: isDashboardEnabled(),
        crewsEnabled: isCrewsEnabled(),
        newLook: isNewLookEnabled(),
        analytics: loadAnalyticsSettings(),
      }),
    )
    .catch(() => ({
      dashboardEnabled: false,
      crewsEnabled: false,
      newLook: false,
      analytics: null,
    }));
  const origin = import("./server/public-origin.server")
    .then(({ getPublicOrigin }) => getPublicOrigin().origin)
    .catch(() => null);
  try {
    const { loadRootNavigation } = await import("./server/root-navigation.server");
    return {
      ...(await loadRootNavigation(request)),
      updateStatus: await updateStatus,
      ...(await switches),
      origin: await origin,
    };
  } catch {
    return {
      ...LOGGED_OUT,
      updateStatus: await updateStatus,
      ...(await switches),
      origin: await origin,
    };
  }
}

/**
 * A View as address never changes anything (see view-as.server), and a
 * signed-in browser's 30 days restart on each visit (see login-renewal.server).
 */
export const middleware: Route.MiddlewareFunction[] = [
  async ({ request }, next) => {
    const { refuseViewAsChanges } = await import("./server/view-as.server");
    return refuseViewAsChanges(request) ?? next();
  },
  async ({ request }, next) => {
    const { renewLoginCookie } = await import("./server/login-renewal.server");
    return renewLoginCookie(request, next);
  },
];

export function shouldRevalidate({
  formMethod,
  formAction,
  defaultShouldRevalidate,
}: ShouldRevalidateFunctionArgs) {
  return isDashboardSave(formMethod, formAction) ? false : defaultShouldRevalidate;
}

export const clientMiddleware: Route.ClientMiddlewareFunction[] = [
  keepPageOnLostConnection,
];

// Any address no route knows ends here; search engines leave it out.
export function meta({ error }: Route.MetaArgs) {
  if (isRouteErrorResponse(error) && error.status === 404)
    return [
      { title: "Page not found · Clash Lens" },
      { name: "robots", content: "noindex" },
    ];
  return [
    { title: "Clash Lens" },
    {
      name: "description",
      content: "Legend League results, rankings and armies for all Legend I Players.",
    },
  ];
}

/** A route handle for a page shown on its own, with no site around it and a
 * see-through background: the OBS overlay. */
export interface BareHandle {
  bare: true;
}

function useBarePage(): boolean {
  return useMatches().some((match) => (match.handle as BareHandle | undefined)?.bare);
}

const FONT_FILES = [
  "/fonts/archivo-latin.woff2",
  "/fonts/big-shoulders-display-latin.woff2",
];
const NEW_LOOK_FONT_FILES = [
  "/fonts/reddit-sans-latin.woff2",
  "/fonts/tomorrow-800-latin.woff2",
  "/fonts/saira-latin.woff2",
];

function newLookWithoutLoaderData(): boolean {
  return typeof document === "undefined"
    ? process.env.CLASHLENS_NEW_LOOK === "true"
    : document.documentElement.dataset.look === "a";
}

export function Layout({ children }: { children: ReactNode }) {
  const root = useRouteLoaderData<typeof loader>("root");
  const newLook = root?.newLook ?? newLookWithoutLoaderData();
  const appIcons = newLook ? "/sundown" : "";
  if (useBarePage()) {
    return (
      <html lang="en" className={newLook ? "obs-page obs-sundown" : "obs-page"}>
        <head>
          <meta charSet="utf-8" />
          <meta name="viewport" content="width=device-width, initial-scale=1" />
          <Meta />
          <Links />
        </head>
        <body>
          {children}
          <Scripts />
        </body>
      </html>
    );
  }
  return (
    <html lang="en" data-look={newLook ? "a" : undefined} suppressHydrationWarning>
      <head>
        <meta charSet="utf-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <meta
          name="theme-color"
          content={barColor(newLook).light}
          suppressHydrationWarning
        />
        <meta name="color-scheme" content="light dark" />
        <script dangerouslySetInnerHTML={{ __html: themeInitialization(newLook) }} />
        <link rel="icon" href="/favicon.ico" sizes="32x32" />
        <link
          rel="apple-touch-icon"
          href={`${appIcons}/apple-touch-icon.png`}
          sizes="180x180"
        />
        <link rel="manifest" href={`${appIcons}/site.webmanifest`} />
        {/* The faces brand.css uses on every page, fetched with the page
            instead of after its styles are read. */}
        {(newLook ? NEW_LOOK_FONT_FILES : FONT_FILES).map((href) => (
          <link
            key={href}
            rel="preload"
            href={href}
            as="font"
            type="font/woff2"
            crossOrigin="anonymous"
          />
        ))}
        <Meta />
        <Links />
      </head>
      <body>
        <a className="skip-link" href="#main-content">
          Skip to main content
        </a>
        {newLook ? <Land /> : null}
        {children}
        <footer className="page-footer">
          <p>
            This material is unofficial and is not endorsed by Supercell. For more
            information see Supercell's Fan Content Policy:{" "}
            <a href="https://www.supercell.com/fan-content-policy">
              www.supercell.com/fan-content-policy
            </a>
            .
          </p>
          <nav aria-label="Site information">
            <a href="/blog">Blog</a>
            <DiscordLink />
            <a href="/privacy">Privacy</a>
            <AnalyticsChoicesButton>Analytics choices</AnalyticsChoicesButton>
          </nav>
        </footer>
        <AnalyticsChoiceBanner />
        <Analytics />
        <ScrollRestoration />
        <Scripts />
      </body>
    </html>
  );
}

export default function App() {
  const data = useLoaderData<typeof loader>();
  if (useBarePage()) return <Outlet />;
  return <SiteApp data={data} />;
}

function SiteApp({ data }: { data: RootLoaderData }) {
  const location = useLocation();
  const previousPath = useRef(location.pathname);
  useRememberShownPage();
  usePreloadInlineAnswerCode();
  usePreloadTabCode(data.crewsEnabled === true);
  useReplayGrowOnOpen();
  useDismissPopovers();
  useEffect(() => {
    if (previousPath.current !== location.pathname && !location.hash) {
      document.getElementById("main-content")?.focus({ preventScroll: true });
    }
    previousPath.current = location.pathname;
  }, [location.pathname, location.hash]);
  return (
    <>
      <SiteHeader data={data} />
      {data.updateStatus ? <UpdatesNotice status={data.updateStatus} /> : null}
      <BackLink />
      <Outlet />
    </>
  );
}

// A closed details element's contents keep their old styles, so its menu's
// grow (app.css) would play only on the first open. Each time one opens,
// restart its contents' animations before the next frame is drawn.
function useReplayGrowOnOpen() {
  useEffect(() => {
    const observer = new MutationObserver((changes) => {
      for (const { target } of changes) {
        if (!(target instanceof HTMLDetailsElement) || !target.open) continue;
        for (const panel of target.querySelectorAll<HTMLElement>(
          ":scope > :not(summary)",
        )) {
          panel.style.animation = "none";
          void panel.offsetWidth;
          panel.style.animation = "";
        }
      }
    });
    observer.observe(document.body, {
      subtree: true,
      attributes: true,
      attributeFilter: ["open"],
    });
    return () => observer.disconnect();
  }, []);
}

const TAB_ROUTES = [
  "routes/dashboard",
  "routes/tracked-leaderboard",
  "routes/army-analytics",
  "routes/player",
];

// Floating <details> popovers (info tips, freshness notes, confirmations,
// day-status notes, Watchlist menus, base-strength notes) close when tapping
// outside or pressing Escape so they never stay stuck over the page on phones
// or desktops.
const POPOVER_CLASSES = [
  "dash-info",
  "player-freshness",
  "player-update-mobile",
  "last-days-info",
  "analytics-rule",
  "day-status",
  "crew-confirm",
  "goal-plan",
  "group-create",
  "group-more",
  "opponents-strength",
];

export function dismissPopovers(
  root: ParentNode,
  keep: Node | null,
  refocus: Element | null,
) {
  for (const open of root.querySelectorAll<HTMLDetailsElement>("details[open]")) {
    if (!POPOVER_CLASSES.some((name) => open.classList.contains(name))) continue;
    if (keep && open.contains(keep)) continue;
    const hadFocus = refocus !== null && open.contains(refocus);
    open.open = false;
    if (hadFocus) open.querySelector("summary")?.focus();
  }
}

function useDismissPopovers() {
  useEffect(() => {
    const onPointerDown = (event: PointerEvent) =>
      dismissPopovers(document, event.target as Node | null, null);
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") dismissPopovers(document, null, document.activeElement);
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, []);
}

type TabManifest = {
  routes: Record<
    string,
    { module: string; imports?: string[]; css?: string[] } | undefined
  >;
};

// Download the code and styles of the pages a tap most often opens, so a first
// tap on one waits only for its data. Skipped on Data Saver or slow mobile
// connections, read as the downloads would start, so preloads never compete
// with the Clasher's own requests.
export function preloadTabCode(
  manifest: TabManifest,
  crews: boolean,
  connection: { saveData?: boolean; effectiveType?: string } | undefined,
) {
  if (
    connection?.saveData ||
    connection?.effectiveType === "slow-2g" ||
    connection?.effectiveType === "2g" ||
    connection?.effectiveType === "3g"
  )
    return;
  for (const id of crews ? [...TAB_ROUTES, "routes/crews"] : TAB_ROUTES) {
    const route = manifest.routes[id];
    if (route === undefined) continue;
    for (const href of [route.module, ...(route.imports ?? [])]) preloadModule(href);
    for (const href of route.css ?? []) preload(href, { as: "style" });
    void import(/* @vite-ignore */ route.module).then(
      (module: { links?: () => { rel?: string; href?: string }[] }) => {
        for (const link of module.links?.() ?? []) {
          if (link.rel === "stylesheet" && link.href) preload(link.href, { as: "style" });
        }
      },
      () => {},
    );
  }
}

function usePreloadTabCode(crews: boolean) {
  const manifest = useContext(UNSAFE_FrameworkContext)?.manifest;
  useEffect(() => {
    if (manifest === undefined) return;
    const timer = setTimeout(
      () =>
        preloadTabCode(
          manifest,
          crews,
          (
            navigator as Navigator & {
              connection?: { saveData?: boolean; effectiveType?: string };
            }
          ).connection,
        ),
      1000,
    );
    return () => clearTimeout(timer);
  }, [manifest, crews]);
}

// Tapping a tab again while its page loads would start the load over.
function useIgnoreRepeatTap() {
  const navigation = useNavigation();
  return (event: MouseEvent<HTMLAnchorElement>) => {
    const next = navigation.location;
    const plain =
      event.button === 0 &&
      !event.metaKey &&
      !event.ctrlKey &&
      !event.shiftKey &&
      !event.altKey;
    if (
      plain &&
      next &&
      next.pathname + next.search === event.currentTarget.getAttribute("href")
    )
      event.preventDefault();
  };
}

// The tabs, most useful first. Home and Crews follow their switches. Home is
// the front page, or the dashboard once signed in, as on the phone tabs. A
// player's page is none of them, so no tab is lit there.
function SiteTabs({ data }: { data: RootLoaderData | undefined }) {
  const ignoreRepeatTap = useIgnoreRepeatTap();
  return (
    <>
      {data?.dashboardEnabled && (
        <NavLink to="/" end onClick={ignoreRepeatTap}>
          Home
        </NavLink>
      )}
      <NavLink to="/leaderboards/tracked?view=live&page=1" onClick={ignoreRepeatTap}>
        Rankings
      </NavLink>
      <NavLink to="/analytics/armies" onClick={ignoreRepeatTap}>
        Analytics
      </NavLink>
      {data?.crewsEnabled && (
        <NavLink to="/crews" onClick={ignoreRepeatTap}>
          Crews
        </NavLink>
      )}
      <NavLink to="/account/watchlists" onClick={ignoreRepeatTap}>
        Watchlists
      </NavLink>
      <NavLink to="/blog" onClick={ignoreRepeatTap}>
        Blog
      </NavLink>
    </>
  );
}

const TAB_ICONS = {
  home: "M4 4h7v7H4zM13 4h7v4h-7zM13 10h7v10h-7zM4 13h7v7H4z",
  rankings:
    "M8 4h8v5a4 4 0 0 1-8 0zM8 6H5a3 3 0 0 0 3 4M16 6h3a3 3 0 0 1-3 4M12 13v4M8 20h8",
  analytics: "M5 20V11M12 20V5M19 20v-7",
  crews:
    "M9 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM3 20c0-3 3-5 6-5s6 2 6 5M17 11a2.5 2.5 0 1 0 0-5M18 15c2 .5 3 2 3 4",
  watchlists:
    "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z",
  blog: "M5 4h14v16H5zM9 8h6M9 12h6M9 16h3",
  chat: "M21 12a8 8 0 0 1-11.7 7.1L4 20.5l1.3-4.8A8 8 0 1 1 21 12zM9 12h.01M15 12h.01",
} as const;

function TabIcon({ name }: { name: keyof typeof TAB_ICONS }) {
  return (
    <svg
      width="22"
      height="22"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={TAB_ICONS[name]} />
    </svg>
  );
}

// Below 64rem, the same tabs for everyone: Rankings, Analytics, Home (the
// front page, or the dashboard once signed in) in the middle, and Crews, then
// More with Watchlists, Blog and Join Discord. The account (your profile,
// Settings and Sign out, or Sign in) is only in the top bar. Home keeps the
// middle slot even with Crews switched off. Watchlists and Crews explain why
// they need an account when opened signed out (NeedsAccount). A tapped tab looks chosen, with a
// loading line, from the tap until its page shows (the `pending` class
// NavLink adds); see site-header.css.
function BottomTabs({ data }: { data: RootLoaderData | undefined }) {
  const location = useLocation();
  const ignoreRepeatTap = useIgnoreRepeatTap();
  const inMore = ["/account/watchlists", "/blog"].some(
    (path) => location.pathname === path || location.pathname.startsWith(`${path}/`),
  );
  return (
    <nav className="bottom-tabs" aria-label="Main navigation">
      <NavLink
        className="bottom-tab"
        to="/leaderboards/tracked?view=live&page=1"
        onClick={ignoreRepeatTap}
      >
        <TabIcon name="rankings" />
        Rankings
      </NavLink>
      <NavLink className="bottom-tab" to="/analytics/armies" onClick={ignoreRepeatTap}>
        <TabIcon name="analytics" />
        Analytics
      </NavLink>
      <NavLink className="bottom-tab" to="/" end onClick={ignoreRepeatTap}>
        <TabIcon name="home" />
        Home
      </NavLink>
      {data?.crewsEnabled && (
        <NavLink className="bottom-tab" to="/crews" onClick={ignoreRepeatTap}>
          <TabIcon name="crews" />
          Crews
        </NavLink>
      )}
      <SiteMenu current={inMore}>
        <div className="site-menu-tabs">
          <NavLink to="/account/watchlists" onClick={ignoreRepeatTap}>
            <TabIcon name="watchlists" />
            Watchlists
          </NavLink>
          <NavLink to="/blog" onClick={ignoreRepeatTap}>
            <TabIcon name="blog" />
            Blog
          </NavLink>
        </div>
        <div className="site-menu-extras">
          <DiscordLink icon />
        </div>
      </SiteMenu>
    </nav>
  );
}

function DiscordLink({ icon = false }: { icon?: boolean }) {
  return (
    <a
      className="nav-link nav-discord"
      href={DISCORD_INVITE_URL}
      target="_blank"
      rel="noopener noreferrer"
    >
      {icon ? <TabIcon name="chat" /> : null}
      Join Discord
      <span className="sr-only">, opens in a new tab</span>
    </a>
  );
}

// Any tap that changes page or submits a form shows a loading line along the
// top bar until the answer arrives, so a slow request never looks missed.
function PageLoading() {
  return useNavigation().state !== "idle" ? (
    <span className="page-loading" aria-hidden="true" />
  ) : null;
}

// Sign-in pages already offer both ways in, so they pass on where the
// Clasher was going (their own returnPath) instead of coming back to themselves.
const SIGN_IN_PAGES = new Set(["/login", "/signup", "/account/setup"]);
const TRANSIENT_RETURN_PARAMS = ["saved", "logout"] as const;

function currentReturnPath(pathname: string, search: string): string {
  if (!search) return pathname;
  const params = new URLSearchParams(search);
  for (const key of TRANSIENT_RETURN_PARAMS) params.delete(key);
  const kept = params.toString();
  return kept ? `${pathname}?${kept}` : pathname;
}

// The same top bar on every page, error pages included. Without the root
// data (the server failed before it), it shows the signed-out menu. The
// sign-in page drops its Sign in, which would only open itself. Below
// 64rem the tabs move to a bar at the bottom of the screen, in thumb reach.
function SiteHeader({ data }: { data: RootLoaderData | undefined }) {
  const location = useLocation();
  const back = SIGN_IN_PAGES.has(location.pathname)
    ? new URLSearchParams(location.search).get("returnPath")
    : currentReturnPath(location.pathname, location.search);
  const signIn = back ? `/login?returnPath=${encodeURIComponent(back)}` : "/login";
  // A busy moment can leave the account's name unread (see
  // loadRootNavigation); the menu keeps the name it already showed for the
  // same login.
  const named = useRef<RootLoaderData | undefined>(undefined);
  if (data?.loggedIn && data.accountLabel !== null) named.current = data;
  else if (named.current?.loginKey !== data?.loginKey) named.current = undefined;
  const account = named.current ?? data;
  const accountPath = account?.accountUsername
    ? `/users/${encodeURIComponent(account.accountUsername)}`
    : "/account";
  return (
    <header className="site-header">
      <PageLoading />
      <Link className="site-brand" to="/" aria-label="Clash Lens">
        <img
          className="site-brand-logo"
          src="/images/clashlens-wordmark.svg"
          alt=""
          width="78"
          height="48"
        />
        {data?.newLook ? (
          <img
            className="site-brand-mark"
            src="/images/mark-cl-block.svg"
            alt=""
            width="44"
            height="44"
          />
        ) : null}
      </Link>
      <nav className="primary-nav" aria-label="Main navigation">
        <SiteTabs data={data} />
      </nav>
      <div className="site-nav">
        {location.pathname !== "/search" ? (
          <HeaderSearch key={location.pathname} />
        ) : null}
        <ThemeToggle />
        {data?.loggedIn ? (
          <AccountMenu
            label={account?.accountLabel ?? "Account"}
            accountPath={accountPath}
            logoutIdempotencyKey={data.logoutIdempotencyKey ?? ""}
          />
        ) : location.pathname === "/login" ? null : (
          <Link className="nav-link nav-link-primary" to={signIn}>
            Sign in
          </Link>
        )}
      </div>
      <BottomTabs data={data} />
    </header>
  );
}

export function ErrorBoundary({ error }: Route.ErrorBoundaryProps) {
  const isNotFound = isRouteErrorResponse(error) && error.status === 404;
  const location = useLocation();
  const data = useRouteLoaderData<typeof loader>("root");
  const needsAccount = needsAccountOf(error);
  useErrorEvent(needsAccount ? null : isNotFound ? "not_found" : "error");
  if (needsAccount) {
    return (
      <>
        <SiteHeader data={data} />
        <NeedsAccount pathname={location.pathname} returnPath={needsAccount.returnPath} />
      </>
    );
  }
  return (
    <>
      <SiteHeader data={data} />
      <main
        id="main-content"
        tabIndex={-1}
        className="page-shell narrow-shell"
        role="alert"
      >
        <p className="eyebrow">Clash Lens</p>
        <h1>{isNotFound ? "Page not found" : "The page could not be loaded"}</h1>
        <p>
          {isNotFound
            ? "This page doesn't exist."
            : "The website returned a safe error. Saved data is not changed by this page error."}
        </p>
        <p className="hero-actions">
          {isNotFound ? null : (
            <a
              className="button button-primary"
              href={`${location.pathname}${location.search}`}
            >
              Try again
            </a>
          )}
          <a
            className={`button ${isNotFound ? "button-primary" : "button-secondary"}`}
            href="/"
          >
            Go to Clash Lens
          </a>
        </p>
      </main>
    </>
  );
}

function needsAccountOf(error: unknown): NeedsAccountData | null {
  if (!isRouteErrorResponse(error) || error.status !== 401) return null;
  const value = error.data as Partial<NeedsAccountData> | null;
  return value?.needsAccount === true
    ? {
        needsAccount: true,
        returnPath: typeof value.returnPath === "string" ? value.returnPath : null,
      }
    : null;
}

export function headers() {
  return { "Cache-Control": "no-store" };
}
