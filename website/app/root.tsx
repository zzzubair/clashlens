import type { RootLoaderData } from "./lib/root-data";
import { useEffect, useRef, type ReactNode } from "react";
import {
  Links,
  Meta,
  Outlet,
  Scripts,
  ScrollRestoration,
  isRouteErrorResponse,
  useLoaderData,
  useLocation,
  useMatches,
  useRouteLoaderData,
  type LoaderFunctionArgs,
  type ShouldRevalidateFunctionArgs,
} from "react-router";

import type { Route } from "./+types/root";
import {
  Analytics,
  AnalyticsChoiceBanner,
  AnalyticsChoicesButton,
  useErrorEvent,
} from "./components/Analytics";
import { isDashboardSave } from "./lib/dashboard";
import {
  LOGGED_OUT,
  keepPageOnLostConnection,
  usePreloadInlineAnswerCode,
  useRememberShownPage,
} from "./lib/keep-page";
import { NeedsAccount, type NeedsAccountData } from "./ui/gate";
import {
  LoadingLine,
  SiteBar,
  SiteFoot,
  TabBar,
  UpdatesLine,
  themeScript,
} from "./ui/shell";
import { Sky } from "./ui/sky";
import "./ui/system.css";
import "./ui/shell.css";
import "./ui/charts.css";

export async function loader({ request }: LoaderFunctionArgs): Promise<RootLoaderData> {
  const updateStatus = import("./server/update-status.server")
    .then(({ loadUpdateStatus }) => loadUpdateStatus())
    .catch(() => null);
  const switches = import("./server/config.server")
    .then(({ isDashboardEnabled, isCrewsEnabled, loadAnalyticsSettings }) => ({
      dashboardEnabled: isDashboardEnabled(),
      crewsEnabled: isCrewsEnabled(),
      analytics: loadAnalyticsSettings(),
    }))
    .catch(() => ({ dashboardEnabled: false, crewsEnabled: false, analytics: null }));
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

/** A dashboard save changes nothing the navigation bar shows. */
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
  "/fonts/tomorrow-800-latin.woff2",
  "/fonts/saira-latin.woff2",
  "/fonts/reddit-sans-latin.woff2",
];

export function Layout({ children }: { children: ReactNode }) {
  if (useBarePage()) {
    return (
      <html lang="en" className="obs-page">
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
    <html lang="en" suppressHydrationWarning>
      <head>
        <meta charSet="utf-8" />
        <meta
          name="viewport"
          content="width=device-width, initial-scale=1, viewport-fit=cover"
        />
        <meta name="theme-color" content="#2f95dc" suppressHydrationWarning />
        <meta name="color-scheme" content="light dark" />
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
        <link rel="icon" href="/favicon.ico" sizes="32x32" />
        <link rel="apple-touch-icon" href="/apple-touch-icon.png" sizes="180x180" />
        <link rel="manifest" href="/site.webmanifest" />
        {FONT_FILES.map((href) => (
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
        <a className="skip" href="#main-content">
          Skip to main content
        </a>
        {children}
        <SiteFoot
          analyticsButton={
            <AnalyticsChoicesButton>Analytics choices</AnalyticsChoicesButton>
          }
        />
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
  const location = useLocation();
  const bare = useBarePage();
  const previousPath = useRef(location.pathname);
  useRememberShownPage();
  usePreloadInlineAnswerCode();
  useDismissPopovers();
  useEffect(() => {
    if (previousPath.current !== location.pathname && !location.hash) {
      document.getElementById("main-content")?.focus({ preventScroll: true });
    }
    previousPath.current = location.pathname;
  }, [location.pathname, location.hash]);
  if (bare) return <Outlet />;
  return (
    <>
      <LoadingLine />
      <SiteBar data={data} />
      <UpdatesLine status={data.updateStatus} />
      <Outlet />
      <TabBar data={data} />
    </>
  );
}

// Open menus and notes (native details) close on a tap outside or Escape.
function useDismissPopovers() {
  useEffect(() => {
    const close = (keep: Node | null) => {
      for (const open of document.querySelectorAll<HTMLDetailsElement>(
        "details.pop[open]",
      )) {
        if (keep && open.contains(keep)) continue;
        open.open = false;
      }
    };
    const onPointer = (e: PointerEvent) => close(e.target as Node);
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      const open = document.querySelector<HTMLDetailsElement>("details.pop[open]");
      if (!open) return;
      close(null);
      open.querySelector("summary")?.focus();
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, []);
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
        <SiteBar data={data} />
        <NeedsAccount pathname={location.pathname} returnPath={needsAccount.returnPath} />
        <TabBar data={data} />
      </>
    );
  }
  return (
    <>
      <SiteBar data={data} />
      <main id="main-content" tabIndex={-1} role="alert">
        <Sky>
          <div className="wrap ph">
            <h1 className="t-display">
              {isNotFound ? "Page not found" : "The page could not be loaded"}
            </h1>
            <p className="lede">
              {isNotFound
                ? "This page isn’t on the map. The link may be old or mistyped."
                : "Something went wrong showing this page. Your saved data is unchanged."}
            </p>
          </div>
        </Sky>
        <div className="wrap gate-body">
          <div className={`empty${isNotFound ? "" : " is-error"}`}>
            <p className="gate-actions">
              {isNotFound ? null : (
                <a
                  className="btn btn-sky"
                  href={`${location.pathname}${location.search}`}
                >
                  Try again
                </a>
              )}
              <a className={`btn ${isNotFound ? "btn-sky" : "btn-quiet"}`} href="/">
                Go to Clash Lens
              </a>
            </p>
          </div>
        </div>
      </main>
      <TabBar data={data} />
    </>
  );
}

/** A page that needs an account, opened while signed out; see requireLogin. */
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
