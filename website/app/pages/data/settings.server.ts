import { data, redirect } from "react-router";
import type { VerifiedPlayer } from "../../lib/account-contracts";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import { normalizePlayerTag } from "../../lib/player-tag";
import type { Route } from "../+types/settings";

const NO_STORE = { "Cache-Control": "no-store" };

/** This page; every save comes back here with `?saved=`. */
const PAGE = "/account/settings";

const PROVIDERS = ["google", "discord"] as const;

type Provider = (typeof PROVIDERS)[number];

const PROVIDER_LABELS: Record<Provider, string> = {
  google: "Google",
  discord: "Discord",
};

export interface SettingsLoaderData {
  username: string;
  displayName: string;
  providers: string[];
  players: VerifiedPlayer[];
  /** The default player: the one the Discord bot's /stats uses when none is named. */
  defaultPlayer: string | null;
  saved: Saved | null;
  idempotencyKey: string;
  error: WebsiteErrorResponse | null;
}

/** What the last save says at the top of the page. */
export interface Saved {
  text: string;
  failed: boolean;
}

export interface SettingsActionData {
  idempotencyKey: string;
  displayName: string;
  displayNameError: string | null;
  error: WebsiteErrorResponse | null;
}

/**
 * GET /account/settings — the signed-in Clasher's settings on one page: the
 * display name, their Clash players and which one is the default player, and
 * how they sign in. An identity with no account yet goes to setup.
 */
export async function loader({ request }: Route.LoaderArgs) {
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  const saved = savedMessage(new URL(request.url).searchParams);
  try {
    const { createPythonClient } = await import("../../services/python.server");
    const client = createPythonClient(identity);
    const [account, summary] = await Promise.all([
      client.getAccount(),
      client.getAccountSummary(),
    ]);
    return data<SettingsLoaderData>(
      {
        username: account.username,
        displayName: account.displayName,
        providers: account.providers,
        players: summary.verifiedPlayers,
        defaultPlayer: summary.defaultPlayer,
        saved,
        idempotencyKey: freshIdempotencyKey(),
        error: null,
      },
      { headers: NO_STORE },
    );
  } catch (cause) {
    const { isAccountNotFoundError } = await import("../../server/actions.server");
    if (isAccountNotFoundError(cause)) throw redirect("/account/setup");
    const { safeWebsiteError } = await import("../../server/errors.server");
    return data<SettingsLoaderData>(
      {
        username: "",
        displayName: "",
        providers: [],
        players: [],
        defaultPlayer: null,
        saved: null,
        idempotencyKey: freshIdempotencyKey(),
        error: safeWebsiteError(cause),
      },
      { status: 503, headers: NO_STORE },
    );
  }
}

/** The line a finished save shows, from `?saved=`. Only fixed words and a
 * checked player tag ever reach the page. */
function savedMessage(params: URLSearchParams): Saved | null {
  const saved = params.get("saved");
  const done = (text: string) => ({ text, failed: false });
  if (saved === "name") return done("Display name saved.");
  if (saved === "default") return done("Default player saved.");
  if (saved === "default-failed") {
    return { text: "The default player could not be saved. Try again.", failed: true };
  }
  if (saved === "unlinked") {
    const tag = normalizePlayerTag(params.get("tag") ?? "");
    return done(tag === null ? "Player unlinked." : `${tag} unlinked.`);
  }
  for (const provider of PROVIDERS) {
    const label = PROVIDER_LABELS[provider];
    if (saved === `${provider}-connected`) return done(`${label} connected.`);
    if (saved === `${provider}-disconnected`) return done(`${label} disconnected.`);
  }
  return null;
}

/**
 * POST /account/settings — save the display name, choose the default player,
 * or start connecting or disconnecting Google or Discord. Connecting and
 * disconnecting finish at the provider's callback, which comes back here.
 */
export async function action({ request }: Route.ActionArgs) {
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
  const idempotencyKey = form?.["idempotencyKey"] ?? "";
  if (form === null || !actions.isIdempotencyKey(idempotencyKey)) {
    return new Response(null, { status: 400, headers: NO_STORE });
  }
  const { createPythonClient } = await import("../../services/python.server");
  const client = createPythonClient(identity);

  if (form["intent"] === "display-name") {
    const displayName = form["displayName"] ?? "";
    const reply = (
      status: number,
      displayNameError: string | null,
      error: WebsiteErrorResponse | null = null,
    ) =>
      data<SettingsActionData>(
        {
          idempotencyKey: actions.freshIdempotencyKey(),
          displayName,
          displayNameError,
          error,
        },
        { status, headers: NO_STORE },
      );
    const checked = actions.validateAccountNames({ username: "", displayName });
    if (checked.fieldErrors.displayName) {
      return reply(400, checked.fieldErrors.displayName);
    }
    try {
      const account = await client.getAccount();
      await client.updateAccount(
        {
          username: account.username,
          displayName: checked.displayName as string,
          preferences: account.preferences,
        },
        idempotencyKey,
      );
    } catch (cause) {
      const outcome = actions.mapAccountNameError(cause);
      if (outcome.kind === "account_not_found") throw redirect("/account/setup");
      if (outcome.kind === "field") {
        return reply(outcome.status, outcome.fieldErrors.displayName ?? null);
      }
      if (outcome.kind === "general") return reply(422, null, outcome.generalError);
      throw redirect(PAGE);
    }
    return redirect(`${PAGE}?saved=name`, { headers: NO_STORE });
  }

  if (form["intent"] === "default-player") {
    try {
      await client.setDefaultPlayer(form["tag"] ?? "", idempotencyKey);
    } catch {
      return redirect(`${PAGE}?saved=default-failed`, { headers: NO_STORE });
    }
    return redirect(`${PAGE}?saved=default`, { headers: NO_STORE });
  }

  const intent = form["intent"];
  const provider = form["provider"];
  if (
    (intent !== "link" && intent !== "unlink") ||
    (provider !== "google" && provider !== "discord")
  ) {
    return new Response(null, { status: 400, headers: NO_STORE });
  }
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
      provider,
      intent,
      PAGE,
      cookies.createLoginSessionBinding(loginCookie),
    );
  } catch {
    throw redirect("/login");
  }
}

export function headers() {
  return NO_STORE;
}
