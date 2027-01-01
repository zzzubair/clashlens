import { useContext, useEffect } from "react";
import { preload, preloadModule } from "react-dom";
import {
  isRouteErrorResponse,
  UNSAFE_DataRouterContext,
  UNSAFE_FrameworkContext,
  useLocation,
  type DataStrategyResult,
  type MiddlewareFunction,
  type ShouldRevalidateFunctionArgs,
} from "react-router";

import type { WebsiteErrorResponse } from "./contracts";
import type { RootLoaderData } from "../lib/root-data";
import analyticsSheetStyles from "../analytics-sheet.css?url";
import analyticsStyles from "../analytics.css?url";
import detailsStyles from "../details.css?url";

// What the header shows when the account cannot be read.
export const LOGGED_OUT: RootLoaderData = {
  loggedIn: false,
  accountLabel: null,
  accountUsername: null,
  logoutIdempotencyKey: null,
  loginKey: null,
  updateStatus: null,
};

// The address the browser shows now, so only its own re-read can keep it.
let shownPage: string | null = null;

export function rememberShownPage(url: string) {
  shownPage = url;
}

let retryingPage: string | null = null;
let retries = 0;

export const RETRY_DEADLINE_MS = 12_000;

// Resolves when the re-read settles or after the deadline, whichever is first,
// so a stalled reply gives Try again back. The page stays kept until it settles.
export function retryShownPage(revalidate: () => Promise<void>): Promise<void> {
  retryingPage = shownPage;
  const retry = (retries += 1);
  let timer: ReturnType<typeof setTimeout> | undefined;
  const read = revalidate().finally(() => {
    clearTimeout(timer);
    if (retry === retries) retryingPage = null;
  });
  return Promise.race([
    read,
    new Promise<void>((resolve) => {
      timer = setTimeout(resolve, RETRY_DEADLINE_MS);
    }),
  ]);
}

export function useRememberShownPage() {
  const { pathname, search } = useLocation();
  useEffect(() => {
    rememberShownPage(pathname + search);
    return () => {
      shownPage = null;
    };
  });
}

// The browser fetches a route's code the first time it is used, and React
// Router reloads the whole page when that fetch fails. Download the code for
// the requests that answer inline with the page, so they still work offline.
export function usePreloadInlineAnswerCode() {
  const manifest = useContext(UNSAFE_FrameworkContext)?.manifest;
  preloadRouteCode(manifest?.routes["routes/refresh"]);
}

const STYLES_NAMED_IN_LINKS: Record<string, string[] | undefined> = {
  "routes/army-analytics": [analyticsStyles, analyticsSheetStyles],
  "routes/player": [detailsStyles],
};

export function routeStyleLinks(id: string) {
  return (STYLES_NAMED_IN_LINKS[id] ?? []).map((href) => ({ rel: "stylesheet", href }));
}

export function usePreloadOpeningPage() {
  const framework = useContext(UNSAFE_FrameworkContext);
  const router = useContext(UNSAFE_DataRouterContext)?.router;
  useEffect(
    () =>
      router?.subscribe(({ navigation }) => {
        if (framework && navigation.matches)
          preloadOpeningPage(framework, navigation.matches);
      }),
    [framework, router],
  );
}

export function preloadOpeningPage(
  { manifest, routeModules }: { manifest: PageFiles; routeModules: object },
  matches: { route: { id: string } }[],
) {
  for (const { route } of matches) {
    if (route.id in routeModules) continue;
    preloadRouteCode(manifest.routes[route.id]);
    for (const { href } of routeStyleLinks(route.id)) preload(href, { as: "style" });
  }
}

type PageFiles = {
  routes: Record<string, { module: string; imports?: string[] } | undefined>;
};

function preloadRouteCode(route: PageFiles["routes"][string]) {
  if (route === undefined) return;
  for (const href of [route.module, ...(route.imports ?? [])]) preloadModule(href);
}

// No answer from the website: the phone was offline or just woke, the
// connection dropped mid-answer, or a proxy sent its own error page.
// Form submissions arrive wrapped as data(error), so look inside first.
function lostConnection(result: unknown) {
  const error =
    result instanceof Object &&
    "type" in result &&
    result.type === "DataWithResponseInit" &&
    "data" in result
      ? result.data
      : result;
  return (
    error instanceof TypeError ||
    (isRouteErrorResponse(error) && error.status >= 500) ||
    (error instanceof Error && error.message === "Unable to decode turbo-stream response")
  );
}

// Refresh and dashboard card reads show their own unavailable notice, as when
// the service is down. Each failed read gets its own answer.
function inlineAnswer({ pathname, searchParams }: URL): WebsiteErrorResponse | undefined {
  if (
    /^\/resources\/players\/[^/]+\/refresh$/.test(pathname) ||
    (pathname === "/" && searchParams.has("cards"))
  )
    return {
      error: {
        code: "unavailable",
        message: "Saved data is still available, but the live service is unavailable.",
      },
    };
  return undefined;
}

// Player profiles reread their own data in the background, such as when a phone
// wakes, and the dashboard when a Clasher presses its linked-players Try again.
// A re-read that cannot reach the website leaves the page as the browser
// already has it, and the next re-read tries again; only a page the browser has
// not shown yet can fail. The header never keeps an account it could not read,
// so it shows signed out. Other pages show the error as before.
function keepPage(
  request: Request,
  results: Record<string, DataStrategyResult>,
): Record<string, DataStrategyResult> {
  const url = new URL(request.url);
  const page = url.pathname + url.search;
  const lost = Object.keys(results).filter(
    (id) => results[id].type === "error" && lostConnection(results[id].result),
  );
  if (lost.length === 0) return results;
  const answer = inlineAnswer(url);
  if (answer !== undefined)
    return {
      ...results,
      ...Object.fromEntries(lost.map((id) => [id, { type: "data", result: answer }])),
    };
  if (
    request.method !== "GET" ||
    shownPage !== page ||
    !(url.pathname.startsWith("/players/") || retryingPage === page)
  )
    return results;
  return Object.fromEntries(
    Object.entries(results).flatMap(([id, result]) =>
      !lost.includes(id)
        ? [[id, result]]
        : id === "root"
          ? [[id, { type: "data", result: LOGGED_OUT }]]
          : [],
    ),
  );
}

// Once the error screen shows, no profile is on screen to keep.
export const keepPageOnLostConnection: MiddlewareFunction<
  Record<string, DataStrategyResult>
> = async ({ request }, next) => {
  if (request.method !== "GET") retryingPage = null;
  const results = keepPage(request, await next());
  if (
    !request.signal.aborted &&
    Object.values(results).some(({ type }) => type === "error")
  )
    shownPage = null;
  return results;
};

export function automaticRefreshAcceptedHere({
  currentUrl,
  nextUrl,
  formData,
  actionResult,
}: Pick<
  ShouldRevalidateFunctionArgs,
  "currentUrl" | "nextUrl" | "formData" | "actionResult"
>): boolean {
  return (
    formData?.get("trigger") === "automatic" &&
    Boolean(actionResult?.workId) &&
    currentUrl.pathname + currentUrl.search === nextUrl.pathname + nextUrl.search
  );
}
