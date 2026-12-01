import { data, redirect } from "react-router";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import {
  crewRefusal,
  INVITE_CODE,
  MAX_CREW_SIZE,
  type InvitePreview,
} from "../../lib/crew-contracts";
import { normalizePlayerTag } from "../../lib/player-tag";
import type { Route } from "../+types/crew-join";

const NO_STORE = { "Cache-Control": "no-store" };

/** Each picked account is its own form field, named by this and its tag. */
const JOIN_FIELD = "join:";

export interface JoinLoaderData {
  code: string;
  /** Null for a link that can't be an invite at all. */
  invite: InvitePreview | null;
  signedIn: boolean;
  idempotencyKey: string;
  error: WebsiteErrorResponse | null;
}

export interface JoinActionData {
  idempotencyKey: string;
  tags: string[];
  error: string | WebsiteErrorResponse | null;
}

/** Crews switched on and a well-formed code; anything else is a link that doesn't work. */
async function guard(code: string | undefined): Promise<string | null> {
  const { isCrewsEnabled } = await import("../../server/config.server");
  if (!isCrewsEnabled()) throw data(null, { status: 404 });
  return code !== undefined && INVITE_CODE.test(code) ? code : null;
}

async function setupRedirect(request: Request, cause: unknown): Promise<void> {
  const { isAccountNotFoundError } = await import("../../server/actions.server");
  if (isAccountNotFoundError(cause)) {
    const { accountSetupPath } = await import("../../server/return-path.server");
    const url = new URL(request.url);
    throw redirect(accountSetupPath(url.pathname, url));
  }
}

/**
 * GET /crews/join/:code — the crew an invite link is for. Signed out, the
 * crew and why an account is needed; signed in, which of the clasher's
 * accounts can join. Accounts Clash Lens hasn't checked yet are checked with
 * the game first. A link that doesn't work says so before any sign-in.
 */
export async function loader({ request, params, context }: Route.LoaderArgs) {
  const code = await guard(params.code);
  const actions = await import("../../server/actions.server");
  const idempotencyKey = actions.freshIdempotencyKey();
  const reply = (status: number, value: Omit<JoinLoaderData, "idempotencyKey">) =>
    data<JoinLoaderData>({ ...value, idempotencyKey }, { status, headers: NO_STORE });
  if (code === null) {
    return reply(404, { code: "", invite: null, signedIn: false, error: null });
  }
  const { getWebsiteConfig } = await import("../../server/config.server");
  let identity = null;
  try {
    const config = getWebsiteConfig();
    if (config.loginEnabled) identity = await actions.readLoginIdentity(request, config);
  } catch {
    identity = null;
  }
  try {
    const { getInvite } = await import("../../services/crews.server");
    let invite = await getInvite(identity ?? undefined, code);
    const unchecked = invite.accounts.filter(
      (account) => account.eligibility === "unchecked",
    );
    if (identity && invite.state === "ok" && unchecked.length > 0) {
      const { checkPlayerTag } = await import("../../services/group-players.server");
      const { clientAddressContext } = await import("../../server/client-address.server");
      for (const account of unchecked) {
        await checkPlayerTag(context?.get(clientAddressContext), account.tag);
      }
      invite = await getInvite(identity, code);
    }
    return reply(invite.state === "invalid" ? 404 : 200, {
      code,
      invite,
      signedIn: identity !== null,
      error: null,
    });
  } catch (cause) {
    await setupRedirect(request, cause);
    const { safeWebsiteError } = await import("../../server/errors.server");
    return reply(503, {
      code,
      invite: null,
      signedIn: identity !== null,
      error: safeWebsiteError(cause),
    });
  }
}

export function headers() {
  return NO_STORE;
}

/**
 * POST /crews/join/:code — join with the picked accounts. The private API
 * repeats every check and has the final say. The form keeps its key until
 * the private API gives a final answer, so pressing Join again after a lost
 * answer replays the same requests.
 */
export async function action({ request, params, context }: Route.ActionArgs) {
  const code = await guard(params.code);
  if (code === null) throw data(null, { status: 404 });
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const actions = await import("../../server/actions.server");
  const { getWebsiteConfig } = await import("../../server/config.server");
  const reply = (
    status: number,
    tags: string[],
    error: JoinActionData["error"],
    idempotencyKey = actions.freshIdempotencyKey(),
  ) =>
    data<JoinActionData>({ idempotencyKey, tags, error }, { status, headers: NO_STORE });
  if (!actions.isSameOrigin(request, getWebsiteConfig().publicOrigin)) {
    return reply(403, [], "This page is out of date. Reload and try again.");
  }
  const form = await actions.parseBoundedFormData(request, {
    ...actions.DEFAULT_FORM_LIMITS,
    maxFields: 1 + MAX_CREW_SIZE,
  });
  const idempotencyKey = form?.["idempotencyKey"] ?? "";
  if (form === null || !actions.isIdempotencyKey(idempotencyKey)) {
    return reply(400, [], "That form could not be read. Try again.");
  }
  const tags = Object.keys(form)
    .filter((field) => field.startsWith(JOIN_FIELD))
    .map((field) => normalizePlayerTag(field.slice(JOIN_FIELD.length)))
    .filter((tag): tag is string => tag !== null);
  if (tags.length === 0) {
    return reply(400, tags, "Pick at least one player.", idempotencyKey);
  }
  const { acceptInvite, crewErrorCode, joinCheckingAccounts } =
    await import("../../services/crews.server");
  const { clientAddressContext } = await import("../../server/client-address.server");
  const joined = await joinCheckingAccounts(
    context?.get(clientAddressContext),
    idempotencyKey,
    tags.length,
    (key) => acceptInvite(identity, code, tags, key),
  );
  if (joined.ok) throw redirect(`/crews/${joined.value}?saved=joined`);
  const { cause, unfinished } = joined;
  await setupRedirect(request, cause);
  const status = (cause as { status?: number }).status ?? 503;
  const formKey = unfinished ? idempotencyKey : undefined;
  const message = crewRefusal(
    crewErrorCode(cause),
    (cause as { payload?: object }).payload,
  );
  if (message !== null) return reply(status, tags, message, formKey);
  const { safeWebsiteError } = await import("../../server/errors.server");
  return reply(status, tags, safeWebsiteError(cause), formKey);
}
