import { data, redirect } from "react-router";
import { isInappropriateName, normalizeGroupName } from "../../lib/account-validation";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import {
  crewRefusal,
  DEFAULT_CREW_SIZE,
  MIN_CREW_SIZE,
  MAX_CREW_SIZE,
  type LinkedAccount,
} from "../../lib/crew-contracts";
import { normalizePlayerTag } from "../../lib/player-tag";
import type { Route } from "../+types/crew-new";

const NO_STORE = { "Cache-Control": "no-store" };

/** Each picked account is its own form field, named by this and its tag. */
const JOIN_FIELD = "join:";

export interface NewCrewLoaderData {
  capacity: import("../../lib/crew-contracts").CrewList | null;
  crewCount: number;
  accounts: LinkedAccount[];
  idempotencyKey: string;
  error: WebsiteErrorResponse | null;
}

export interface NewCrewActionData {
  idempotencyKey: string;
  values: { name: string; size: string; tags: string[] };
  fieldErrors: { name?: string; size?: string; accounts?: string };
  generalError: string | WebsiteErrorResponse | null;
}

async function guard(request: Request) {
  const { isCrewsEnabled } = await import("../../server/config.server");
  if (!isCrewsEnabled()) throw data(null, { status: 404 });
  const { requireLogin } = await import("../../server/auth-guard.server");
  return requireLogin(request);
}

async function setupRedirect(request: Request, cause: unknown): Promise<void> {
  const { isAccountNotFoundError } = await import("../../server/actions.server");
  if (isAccountNotFoundError(cause)) {
    const { accountSetupPath } = await import("../../server/return-path.server");
    const url = new URL(request.url);
    throw redirect(accountSetupPath("/crews/new", url));
  }
}

/** GET /crews/new — how many crews the account is in, and its linked accounts. */
export async function loader({ request }: Route.LoaderArgs) {
  const identity = await guard(request);
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  const idempotencyKey = freshIdempotencyKey();
  try {
    const { linkedAccounts, listCrews } = await import("../../services/crews.server");
    const [list, accounts] = await Promise.all([
      listCrews(identity),
      linkedAccounts(identity),
    ]);
    return data<NewCrewLoaderData>(
      {
        capacity: list,
        crewCount: list.crews.length,
        accounts,
        idempotencyKey,
        error: null,
      },
      { headers: NO_STORE },
    );
  } catch (cause) {
    await setupRedirect(request, cause);
    const { safeWebsiteError } = await import("../../server/errors.server");
    return data<NewCrewLoaderData>(
      {
        capacity: null,
        crewCount: 0,
        accounts: [],
        idempotencyKey,
        error: safeWebsiteError(cause),
      },
      { status: 503, headers: NO_STORE },
    );
  }
}

export function headers() {
  return NO_STORE;
}

/**
 * POST /crews/new — make a crew with the picked accounts; the maker is its
 * owner. The private API repeats every check and has the final say. An
 * account Clash Lens has not checked yet is checked with the game, then
 * the crew is made again. The form keeps its key until the private API
 * gives a final answer, so pressing Create again after a lost answer or an
 * unfinished account check makes no second crew.
 */
export async function action({ request, context }: Route.ActionArgs) {
  const identity = await guard(request);
  const actions = await import("../../server/actions.server");
  const { getWebsiteConfig } = await import("../../server/config.server");
  const reply = (
    status: number,
    values: NewCrewActionData["values"],
    outcome: Partial<NewCrewActionData>,
    idempotencyKey = actions.freshIdempotencyKey(),
  ) =>
    data<NewCrewActionData>(
      {
        idempotencyKey,
        values,
        fieldErrors: {},
        generalError: null,
        ...outcome,
      },
      { status, headers: NO_STORE },
    );
  const empty = { name: "", size: String(DEFAULT_CREW_SIZE), tags: [] };
  if (!actions.isSameOrigin(request, getWebsiteConfig().publicOrigin)) {
    return reply(403, empty, {
      generalError: "This page is out of date. Reload and try again.",
    });
  }
  const form = await actions.parseBoundedFormData(request, {
    ...actions.DEFAULT_FORM_LIMITS,
    maxFields: 3 + MAX_CREW_SIZE,
  });
  const idempotencyKey = form?.["idempotencyKey"] ?? "";
  if (form === null || !actions.isIdempotencyKey(idempotencyKey)) {
    return reply(400, empty, { generalError: "That form could not be read. Try again." });
  }
  const tags = Object.keys(form)
    .filter((field) => field.startsWith(JOIN_FIELD))
    .map((field) => normalizePlayerTag(field.slice(JOIN_FIELD.length)))
    .filter((tag): tag is string => tag !== null);
  const values = { name: form["name"] ?? "", size: form["size"] ?? "", tags };
  const name = normalizeGroupName(values.name);
  const size = Number(values.size);
  const fieldErrors: NewCrewActionData["fieldErrors"] = {};
  if (name === null) fieldErrors.name = "Crew name must be 1–80 characters.";
  else if (isInappropriateName(values.name))
    fieldErrors.name = "Choose a different crew name.";
  if (!Number.isInteger(size) || size < MIN_CREW_SIZE || size > MAX_CREW_SIZE) {
    fieldErrors.size = `Places must be a whole number from ${MIN_CREW_SIZE} to ${MAX_CREW_SIZE}.`;
  }
  if (tags.length === 0) fieldErrors.accounts = "Pick at least one account.";
  else if (Number.isInteger(size) && tags.length > size) {
    fieldErrors.accounts = `Pick at most ${size} accounts, or add places.`;
  }
  if (Object.keys(fieldErrors).length > 0) {
    return reply(400, values, { fieldErrors }, idempotencyKey);
  }

  const { createCrew, crewErrorCode, joinCheckingAccounts } =
    await import("../../services/crews.server");
  const { clientAddressContext } = await import("../../server/client-address.server");
  const created = await joinCheckingAccounts(
    context?.get(clientAddressContext),
    idempotencyKey,
    tags.length,
    (key) => createCrew(identity, { name: name as string, size, tags }, key),
  );
  // The new crew opens with its invite link ready to share.
  if (created.ok) throw redirect(`/crews/${created.value}?invite=1`);
  const { cause, unfinished } = created;
  await setupRedirect(request, cause);
  const status = (cause as { status?: number }).status ?? 503;
  const formKey = unfinished ? idempotencyKey : undefined;
  const code = crewErrorCode(cause);
  const message = crewRefusal(code, (cause as { payload?: object }).payload);
  if (message === null) {
    const { safeWebsiteError } = await import("../../server/errors.server");
    return reply(status, values, { generalError: safeWebsiteError(cause) }, formKey);
  }
  const field = code?.startsWith("player_") || code === "crew_full" ? "accounts" : null;
  const refusedField =
    field !== null
      ? { accounts: message }
      : code === "invalid_crew_name"
        ? { name: message }
        : code === "invalid_crew_size"
          ? { size: message }
          : null;
  return refusedField === null
    ? reply(status, values, { generalError: message }, formKey)
    : reply(status, values, { fieldErrors: refusedField }, formKey);
}
