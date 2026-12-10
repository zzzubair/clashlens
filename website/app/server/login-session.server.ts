/**
 * Server-side end of a browser login. The signed login cookie says who signed
 * in and when; logout stores the login's fingerprint, the SHA-256 of the
 * cookie that started it, which renewed cookies carry, with the private API,
 * and every request that relies on the cookie asks the API first, so a copied
 * or renewed cookie stops working once its login has logged out. Other logins
 * of the same user, on other browsers, are not affected by logout. Removing a
 * sign-in connection ends every login signed in through it before the removal,
 * including every later renewal of that login's cookie.
 */

import { PythonApiError } from "../services/python-response.server";
import { requestJson } from "../services/python-transport.server";
import type { LoginSession } from "./auth-cookies.server";
import { createLoginSessionBinding } from "./auth-cookies.server";
import type { LoginIdentity } from "./auth.server";
import { dedupRequestRead } from "./request-cache.server";

export async function isLoginRevoked(
  session: LoginSession,
  loginCookieValue: string,
  timeoutMs?: number,
): Promise<boolean> {
  const binding = createLoginSessionBinding(loginCookieValue);
  const key = `session:${session.provider}\0${session.providerSubject}\0${session.signedInAtMs}\0${binding}`;
  return dedupRequestRead(
    key,
    async (effectiveTimeoutMs) => {
      const payload = await requestJson<{ revoked?: unknown }>(
        "/v1/account/session/check",
        {
          method: "POST",
          body: sessionBody(loginCookieValue, session.signedInAtMs),
          identity: session,
          timeoutMs: effectiveTimeoutMs,
        },
      );
      if (typeof payload?.revoked !== "boolean") {
        throw new PythonApiError(502, { error: "malformed" });
      }
      return payload.revoked;
    },
    timeoutMs,
  );
}

export async function revokeLogin(
  identity: LoginIdentity,
  loginCookieValue: string,
): Promise<void> {
  await requestJson<unknown>("/v1/account/session/revoke", {
    method: "POST",
    body: sessionBody(loginCookieValue),
    identity: identity,
  });
}

function sessionBody(loginCookieValue: string, issuedAtMs?: number): Buffer {
  return Buffer.from(
    JSON.stringify({
      session: createLoginSessionBinding(loginCookieValue),
      ...(issuedAtMs === undefined ? {} : { issued_at_ms: issuedAtMs }),
    }),
    "utf8",
  );
}
