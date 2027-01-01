import { useContext } from "react";
import { preload } from "react-dom";
import {
  UNSAFE_DataRouterContext,
  UNSAFE_FrameworkContext,
  type DataRouter,
  type DataStrategyResult,
  type MiddlewareFunction,
  type Navigation,
} from "react-router";

import { lostConnection } from "./keep-page";

let offered: { page: string; again: () => void } | null = null;

export function offerTryAgain(page: string, again: () => void) {
  const offer = { page, again };
  offered = offer;
  return () => {
    if (offered === offer) offered = null;
  };
}

export function openingPage({
  state,
  location,
  formMethod = "GET",
}: Pick<Navigation, "state" | "location" | "formMethod">): string | null {
  return state === "loading" && location && formMethod === "GET"
    ? location.pathname + location.search
    : null;
}

export const stayWhileTryAgainShows: MiddlewareFunction<
  Record<string, DataStrategyResult>
> = async ({ request }, next) => {
  const results = await next();
  const { pathname, search } = new URL(request.url);
  if (
    request.method !== "GET" ||
    request.signal.aborted ||
    offered?.page !== pathname + search ||
    !Object.values(results).some(
      ({ type, result }) => type === "error" && lostConnection(result),
    )
  )
    return results;
  offered.again();
  return neverSettles();
};

type PageFile = { module: string; css?: string[] };

let watched: DataRouter | undefined;
const code = new Map<string, "arriving" | "lost">();
const pagesOpened = new Set<string>();
let askAgainSameWay: (() => Promise<void>) | undefined;
let websiteCheck: AbortController | undefined;

const neverSettles = () => new Promise<never>(() => {});

const codeStates = ({ matches = [] }: Navigation) =>
  matches.map(({ route }) => code.get(route.id));

function websiteAnswers(): Promise<boolean> {
  websiteCheck?.abort();
  websiteCheck = new AbortController();
  return fetch("/healthz", { cache: "no-store", signal: websiteCheck.signal }).then(
    ({ status }) => status < 500,
    () => false,
  );
}

async function openWholePageOnceWebsiteAnswers(router: DataRouter) {
  const { location, historyAction } = router.state.navigation;
  const answers = await websiteAnswers();
  if (!location || router.state.navigation.location !== location) return;
  if (!answers) return offered?.again();
  const href = router.createHref(location);
  const addressAlreadyChanged = historyAction === "POP";
  if (addressAlreadyChanged) window.location.reload();
  else if (historyAction === "REPLACE") window.location.replace(href);
  else window.location.assign(href);
}

export function tryAgain(router: DataRouter) {
  if (codeStates(router.state.navigation).some(Boolean))
    void openWholePageOnceWebsiteAnswers(router);
  else void (askAgainSameWay ?? router.revalidate)();
}

async function downloadCodeOrKeepPage(id: string, { module, css = [] }: PageFile) {
  for (const href of css) preload(href, { as: "style" });
  try {
    await import(module);
  } catch {
    if (!pagesOpened.has(id) || (await websiteAnswers())) return;
    code.set(id, "lost");
    await neverSettles();
  }
}

function watchCode(
  routes: DataRouter["routes"],
  files: Record<string, PageFile | undefined>,
) {
  for (const { id, lazy, children } of routes) {
    if (children) watchCode(children, files);
    const file = files[id];
    if (!file || typeof lazy !== "object") continue;
    const parts = lazy as Record<string, (() => Promise<unknown>) | undefined>;
    let downloaded: Promise<void> | undefined;
    for (const [part, load] of Object.entries(parts)) {
      if (!load) continue;
      parts[part] = async () => {
        if (!code.has(id)) code.set(id, "arriving");
        await (downloaded ??= downloadCodeOrKeepPage(id, file));
        const loaded = await load();
        code.delete(id);
        return loaded;
      };
    }
  }
}

function watchLinks(router: DataRouter) {
  type Navigate = (to: unknown, options?: { formMethod?: string }) => Promise<void>;
  const navigate = router.navigate as Navigate;
  const watching: Navigate = async (to, options) => {
    const again = () => watching(to, options);
    const isSentForm = (options?.formMethod ?? "get").toLowerCase() !== "get";
    askAgainSameWay = typeof to === "number" || isSentForm ? undefined : again;
    try {
      await navigate(to, options);
    } finally {
      if (askAgainSameWay === again) askAgainSameWay = undefined;
    }
  };
  router.navigate = watching as DataRouter["navigate"];
}

function watchOpenings(router: DataRouter) {
  let last: unknown;
  router.subscribe(({ navigation }) => {
    if (openingPage(navigation) === null || navigation.location === last) return;
    last = navigation.location;
    for (const { route } of navigation.matches ?? []) pagesOpened.add(route.id);
    if (codeStates(navigation).includes("lost"))
      void openWholePageOnceWebsiteAnswers(router);
  });
}

export function useStalledPageRouter(): DataRouter | undefined {
  const router = useContext(UNSAFE_DataRouterContext)?.router;
  const files = useContext(UNSAFE_FrameworkContext)?.manifest.routes;
  if (typeof document !== "undefined" && router && files && watched !== router) {
    watched = router;
    watchCode(router.routes, files);
    watchLinks(router);
    watchOpenings(router);
  }
  return router;
}
