import { useContext, useEffect, useState } from "react";
import { UNSAFE_DataRouterContext, useNavigation, type DataRouter } from "react-router";

import { RETRY_DEADLINE_MS } from "../lib/keep-page";

const visitThatLostCode = new Map<unknown, unknown>();
let reloadAllowed = false;
let openingWholePage = false;

const routesMissingCode = (router: DataRouter) =>
  (router.state.navigation.matches ?? [])
    .map(({ route }) => route)
    .filter(({ lazy }) => lazy);

const codeLostOnEarlierVisit = (router: DataRouter) =>
  routesMissingCode(router).some(
    (route) =>
      visitThatLostCode.has(route) &&
      visitThatLostCode.get(route) !== router.state.navigation.location,
  );

async function websiteAnswers(): Promise<boolean> {
  const limit = new AbortController();
  const timer = setTimeout(() => limit.abort(), RETRY_DEADLINE_MS);
  try {
    const options = { cache: "no-store", signal: limit.signal } as const;
    return (await fetch("/healthz", options)).status < 500;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

function reload() {
  reloadAllowed = true;
  window.location.reload();
  reloadAllowed = false;
}

async function holdLostCodeReload(event: NavigateEvent, router: DataRouter) {
  const { location, formMethod = "GET" } = router.state.navigation;
  const missing = routesMissingCode(router);
  const isLostCodeReload = event.navigationType === "reload" && missing.length > 0;
  if (!isLostCodeReload || !event.cancelable || reloadAllowed) return;
  if (formMethod !== "GET") return;
  event.preventDefault();
  for (const route of missing) visitThatLostCode.set(route, location);
  const answers = await websiteAnswers();
  if (openingWholePage) return;
  if (answers && router.state.navigation.location === location) reload();
}

async function openAgain(router: DataRouter): Promise<boolean> {
  const { location, historyAction } = router.state.navigation;
  const answers = await websiteAnswers();
  if (!answers || !location || router.state.navigation.location !== location)
    return answers;
  if (routesMissingCode(router).length === 0) {
    void router.revalidate();
    return true;
  }
  openingWholePage = true;
  const href = router.createHref(location);
  const addressAlreadyChanged = historyAction === "POP";
  if (addressAlreadyChanged) reload();
  else if (historyAction === "REPLACE") window.location.replace(href);
  else window.location.assign(href);
  return true;
}

export function StalledPage() {
  const router = useContext(UNSAFE_DataRouterContext)?.router;
  const { state, location, formMethod = "GET" } = useNavigation();
  useEffect(() => {
    if (!router) return;
    const hold = (event: NavigateEvent) => void holdLostCodeReload(event, router);
    window.navigation?.addEventListener("navigate", hold);
    return () => window.navigation?.removeEventListener("navigate", hold);
  }, [router]);
  const formSent = state === "loading" && formMethod !== "GET";
  useEffect(() => {
    if (router && formSent && codeLostOnEarlierVisit(router)) reload();
  }, [router, formSent, location]);
  return router && state === "loading" && formMethod === "GET" ? (
    <TryAgain key={location.pathname + location.search} router={router} />
  ) : null;
}

function TryAgain({ router }: { router: DataRouter }) {
  const [step, setStep] = useState<"waiting" | "offered" | "trying">("waiting");
  useEffect(() => {
    if (codeLostOnEarlierVisit(router)) void openAgain(router);
  }, [router]);
  useEffect(() => {
    if (step === "offered") return;
    const timer = setTimeout(() => setStep("offered"), RETRY_DEADLINE_MS);
    return () => clearTimeout(timer);
  }, [step]);
  if (step === "waiting") return null;
  const trying = step === "trying";
  return (
    <div className="page-stalled">
      <p role="alert">Page still loading</p>
      <button
        type="button"
        className="button button-secondary"
        aria-disabled={trying}
        onClick={async () => {
          if (trying) return;
          setStep("trying");
          if (!(await openAgain(router))) setStep("offered");
        }}
      >
        {trying ? "Trying again…" : "Try again"}
      </button>
    </div>
  );
}
