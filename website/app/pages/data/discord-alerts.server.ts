import { redirect } from "react-router";
import type { AttackAlerts } from "../../lib/discord";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import type { Route } from "../+types/discord-alerts";

const NO_STORE = { "Cache-Control": "no-store" };

/** This page; connecting Discord from it comes back here. */
const PAGE = "/account/discord-alerts";

type Kind = "attack" | "summary" | "dark";

/** The outcome of the last switch, its player and which switch it was,
 * shown once at the top of the page. The dark picture switch names no player. */
type Saved = {
  outcome: "on" | "off" | "failed";
  tag: string;
  kind: Kind;
} | null;

/** Each switch's form intent and its query parameter after saving. */
const INTENTS = {
  attack: "attack-alert",
  summary: "day-summary",
  dark: "dark-picture",
} as const;

const PARAMS = { attack: "alerts", summary: "summary", dark: "dark" } as const;

export interface DiscordAlertsLoaderData {
  connected: boolean;
  /** Discord was just connected from this page's Connect button. */
  justConnected: boolean;
  /** Each verified player's attack alert switch; null when unreadable. */
  alerts: AttackAlerts | null;
  saved: Saved;
  idempotencyKey: string;
  error: WebsiteErrorResponse | null;
}

/**
 * GET /account/discord-alerts — each verified player's Discord attack alert
 * switch, or the step to connect Discord first.
 */
export async function loader({
  request,
}: Route.LoaderArgs): Promise<DiscordAlertsLoaderData> {
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  const params = new URL(request.url).searchParams;
  const kind: Kind = params.has("summary")
    ? "summary"
    : params.has("dark")
      ? "dark"
      : "attack";
  const outcome = params.get(PARAMS[kind]);
  const saved: Saved =
    outcome === "on" || outcome === "off" || outcome === "failed"
      ? { outcome, tag: params.get("tag") ?? "", kind }
      : null;
  try {
    const { createPythonClient } = await import("../../services/python.server");
    const { getAttackAlerts } = await import("../../services/discord-alerts.server");
    const [account, alerts] = await Promise.all([
      createPythonClient(identity).getAccount(),
      // The connect step still works when the switches can't be read.
      getAttackAlerts(identity).catch(() => null),
    ]);
    return {
      connected: account.providers.includes("discord"),
      justConnected:
        params.get("saved") === "discord-connected" &&
        account.providers.includes("discord"),
      alerts,
      saved,
      idempotencyKey: freshIdempotencyKey(),
      error: null,
    };
  } catch (error) {
    if (error instanceof Response) throw error;
    const { isAccountNotFoundError } = await import("../../server/actions.server");
    if (isAccountNotFoundError(error)) throw redirect("/account/setup");
    const { safeWebsiteError } = await import("../../server/errors.server");
    return {
      connected: false,
      justConnected: false,
      alerts: null,
      saved: null,
      idempotencyKey: freshIdempotencyKey(),
      error: safeWebsiteError(error),
    };
  }
}

/**
 * POST /account/discord-alerts — turn one player's attack alerts or Legend
 * day summary on or off, or the account's dark attack alert picture, or
 * start connecting Discord, which comes back to this page.
 */
export async function action({ request }: Route.ActionArgs): Promise<Response> {
  if (request.method !== "POST") {
    return new Response(null, { status: 405, headers: NO_STORE });
  }
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const actions = await import("../../server/actions.server");
  const { getWebsiteConfig } = await import("../../server/config.server");

  let config;
  try {
    config = getWebsiteConfig();
  } catch {
    throw redirect("/login");
  }
  if (!actions.isSameOrigin(request, config.publicOrigin)) {
    return new Response(null, { status: 403, headers: NO_STORE });
  }
  const form = await actions.parseBoundedFormData(request);
  if (form === null || !actions.isIdempotencyKey(form["idempotencyKey"] ?? "")) {
    return new Response(null, { status: 400, headers: NO_STORE });
  }
  if (form["intent"] === "connect-discord") {
    const cookies = await import("../../server/auth-cookies.server");
    const loginCookie = actions
      .parseCookieHeader(request.headers.get("cookie"))
      .get(cookies.LOGIN_COOKIE_NAME);
    if (loginCookie === undefined) throw redirect("/login");
    const { startProviderAuthorization } =
      await import("../../server/provider-start.server");
    try {
      return await startProviderAuthorization(
        config,
        "discord",
        "link",
        PAGE,
        cookies.createLoginSessionBinding(loginCookie),
      );
    } catch {
      throw redirect("/login");
    }
  }
  let on = form["on"];
  const kind = (Object.keys(INTENTS) as Kind[]).find(
    (one) => INTENTS[one] === form["intent"],
  );
  if (kind === undefined || (on !== "on" && on !== "off")) {
    return new Response(null, { status: 400, headers: NO_STORE });
  }
  try {
    const { setAttackAlert } = await import("../../services/discord-alerts.server");
    await setAttackAlert(
      identity,
      form["tag"] ?? "",
      on === "on",
      form["idempotencyKey"] ?? "",
      kind === "dark" ? "dark_picture" : kind === "summary" ? "day_summary" : "attack",
    );
  } catch {
    on = "failed";
  }
  const tag = kind === "dark" ? "" : `&tag=${encodeURIComponent(form["tag"] ?? "")}`;
  return redirect(`${PAGE}?${PARAMS[kind]}=${on}${tag}`, { headers: NO_STORE });
}

export function headers() {
  return NO_STORE;
}
