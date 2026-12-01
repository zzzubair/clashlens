import { data, redirect } from "react-router";
import type { VerificationStatus } from "../../lib/account-contracts";
import {
  isVerificationToken,
  normalizeSubmittedPlayerTag,
} from "../../lib/account-validation";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import type { Route } from "../+types/verify-player";

const NO_STORE = { "Cache-Control": "no-store" };

export interface VerifyPlayerLoaderData {
  idempotencyKey: string;
  /** The page to go on to once the player is linked, such as a crew invite. */
  returnPath: string | null;
  /** The crew whose invite that page is. */
  crewName: string | null;
  /** That page is the Dashboard, which `/` is only while its switch is on. */
  toDashboard: boolean;
}

export interface VerifyPlayerActionData {
  /** Fresh idempotency key for the next submission attempt. */
  idempotencyKey: string;
  status: VerificationStatus | null;
  verificationRequestId: string | null;
  fieldErrors: { tag?: string; token?: string };
  generalError: WebsiteErrorResponse | null;
  /** The submitted tag only. The API token never appears in returned data. */
  values: { tag: string };
}

/**
 * GET /account/verify-player — link a player with their in-game API token.
 * The loader carries only a fresh idempotency key; no token state exists
 * server-side before or after submission.
 */
export async function loader({
  request,
}: Route.LoaderArgs): Promise<VerifyPlayerLoaderData> {
  const { requireLogin } = await import("../../server/auth-guard.server");
  await requireLogin(request);
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  const { inviteCrewName } = await import("../../services/crews.server");
  const { isDashboardEnabled } = await import("../../server/config.server");
  const returnPath = await linkReturnPath(
    new URL(request.url).searchParams.get("return"),
  );
  return {
    idempotencyKey: freshIdempotencyKey(),
    returnPath,
    crewName: await inviteCrewName(returnPath),
    toDashboard: returnPath === "/" && isDashboardEnabled(),
  };
}

/** A same-origin page to go on to, or null; never this page or account setup. */
async function linkReturnPath(value: string | null | undefined): Promise<string | null> {
  const { getWebsiteConfig } = await import("../../server/config.server");
  const { returnPathPage, safeReturnPath, ACCOUNT_SETUP_PATH } =
    await import("../../server/return-path.server");
  const path = safeReturnPath(value, getWebsiteConfig().publicOrigin);
  if (path === null) return null;
  const page = returnPathPage(path);
  return page === ACCOUNT_SETUP_PATH || page === "/account/verify-player" ? null : path;
}

/**
 * POST /account/verify-player — submit a player tag and API token to the
 * private Python API. The token travels only inside the same-origin request
 * body, is never returned, stored, cached, or logged, and the response
 * carries only safe status outcomes. A failed attempt returns a fresh
 * idempotency key for the retry.
 */
export async function action({ request, context }: Route.ActionArgs) {
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const actions = await import("../../server/actions.server");
  const { getWebsiteConfig } = await import("../../server/config.server");

  const config = getWebsiteConfig();
  if (!actions.isSameOrigin(request, config.publicOrigin)) {
    return errorResponse(403, {
      error: { code: "forbidden", message: "This action is not allowed." },
    });
  }
  const form = await actions.parseBoundedFormData(request);
  if (form === null) return invalidFormResponse();
  const idempotencyKey = form["idempotencyKey"] ?? "";
  if (!actions.isIdempotencyKey(idempotencyKey)) return invalidFormResponse();

  const rawTag = form["tag"] ?? "";
  const token = form["token"] ?? "";
  const fieldErrors: { tag?: string; token?: string } = {};
  const tag = normalizeSubmittedPlayerTag(rawTag);
  if (tag === null)
    fieldErrors.tag =
      "Enter a valid player tag (letters P, Y, L, Q, G, R, J, C, U, V and digits 0, 2, 8, 9 — use 0, not O).";
  if (!isVerificationToken(token)) {
    fieldErrors.token = "Enter the API token from Clash of Clans.";
  }
  if (fieldErrors.tag || fieldErrors.token) {
    return data<VerifyPlayerActionData>(
      {
        idempotencyKey: actions.freshIdempotencyKey(),
        status: null,
        verificationRequestId: null,
        fieldErrors,
        generalError: null,
        values: { tag: rawTag },
      },
      { status: 400, headers: NO_STORE },
    );
  }

  // The private service also limits each account; this stops one address first.
  const { clientAddressContext } = await import("../../server/client-address.server");
  const { allowVerification, visitorRefusal } = await import("../../server/abuse.server");
  const refusal = visitorRefusal(context?.get(clientAddressContext), allowVerification);
  if (refusal) {
    const { safeWebsiteError } = await import("../../server/errors.server");
    return data<VerifyPlayerActionData>(
      {
        idempotencyKey: actions.freshIdempotencyKey(),
        status: null,
        verificationRequestId: null,
        fieldErrors: {},
        generalError: safeWebsiteError(refusal),
        values: { tag: rawTag },
      },
      { status: refusal.status, headers: NO_STORE },
    );
  }

  try {
    const { createPythonClient } = await import("../../services/python.server");
    const result = await createPythonClient(identity).verifyPlayerToken(
      tag as string,
      token,
      idempotencyKey,
    );
    if (result.status === "linked" || result.status === "already_linked") {
      // The page that sent the clasher here, such as a crew invite, goes on.
      const returnPath = await linkReturnPath(form["return"]);
      if (returnPath !== null) {
        return redirect(returnPath, { status: 303, headers: NO_STORE });
      }
      // The profile confirms the link by showing this tag.
      const linked = encodeURIComponent(result.tag ?? (tag as string));
      return redirect(`/account?linked=${linked}`, { status: 303, headers: NO_STORE });
    }
    return data<VerifyPlayerActionData>(
      {
        idempotencyKey: actions.freshIdempotencyKey(),
        status: result.status,
        verificationRequestId: result.verificationRequestId ?? null,
        fieldErrors: {},
        generalError: null,
        values: { tag: result.tag ?? (tag as string) },
      },
      { status: 200, headers: NO_STORE },
    );
  } catch (cause) {
    if (actions.isAccountNotFoundError(cause)) throw redirect("/account/setup");
    const { safeWebsiteError } = await import("../../server/errors.server");
    const generalError = safeWebsiteError(cause);
    return data<VerifyPlayerActionData>(
      {
        idempotencyKey: actions.freshIdempotencyKey(),
        status: null,
        verificationRequestId: null,
        fieldErrors: {},
        generalError,
        values: { tag: rawTag },
      },
      {
        status: generalError.error.code === "rate_limited" ? 429 : 422,
        headers: NO_STORE,
      },
    );
  }
}

async function errorResponse(status: number, generalError: WebsiteErrorResponse) {
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  return data<VerifyPlayerActionData>(
    {
      status: null,
      verificationRequestId: null,
      idempotencyKey: freshIdempotencyKey(),
      fieldErrors: {},
      generalError,
      values: { tag: "" },
    },
    { status, headers: NO_STORE },
  );
}

async function invalidFormResponse() {
  return errorResponse(400, {
    error: {
      code: "invalid_input",
      message: "Check the submitted value and try again.",
    },
  });
}

export function headers() {
  return NO_STORE;
}
