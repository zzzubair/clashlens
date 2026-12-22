import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  requestJson: vi.fn(),
}));

vi.mock("../../app/services/python-transport.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/python-transport.server")>();
  return { ...actual, requestJson: mocks.requestJson };
});

import { isLoginRevoked } from "../../app/server/login-session.server";
import { runWithRequestCache } from "../../app/server/request-cache.server";
import { createPythonClient } from "../../app/services/python.server";
import { PythonApiError } from "../../app/services/python-response.server";
import { getPublicUser } from "../../app/services/public-user.server";

import { CALENDAR } from "../fixtures/player-route-data";

const IDENTITY = { provider: "google", providerSubject: "sub-123" } as const;
const SESSION = {
  ...IDENTITY,
  issuedAtMs: 1_790_000_000_000,
  signedInAtMs: 1_790_000_000_000,
};
const ACCOUNT_PAYLOAD = {
  username: "nova",
  display_name: "Nova",
  preferences: {},
  providers: ["google"],
};
const PUBLIC_USER_PAYLOAD = {
  username: "nova",
  display_name: "Nova",
  verified_players: [],
  calendar: CALENDAR,
};

describe("request-scoped private API read deduplication", () => {
  beforeEach(() => {
    mocks.requestJson.mockReset();
  });

  it("shares session checks, account reads, and public user reads within one GET request", async () => {
    mocks.requestJson.mockImplementation(async (target: string) => {
      if (target === "/v1/account/session/check") return { revoked: false };
      if (target === "/v1/account") return ACCOUNT_PAYLOAD;
      if (target === "/v1/users/nova") return PUBLIC_USER_PAYLOAD;
      throw new Error(`unexpected target: ${target}`);
    });

    const request = new Request("https://clashlens.example/dashboard");
    await runWithRequestCache(request, async () => {
      const [
        firstCheck,
        secondCheck,
        firstAccount,
        secondAccount,
        firstUser,
        secondUser,
      ] = await Promise.all([
        isLoginRevoked(SESSION, "cookie-value", 250),
        isLoginRevoked(SESSION, "cookie-value"),
        createPythonClient(IDENTITY, { accountReadTimeoutMs: 250 }).getAccount(),
        createPythonClient(IDENTITY).getAccount(),
        getPublicUser("nova"),
        getPublicUser("nova"),
      ]);
      expect(firstCheck).toBe(false);
      expect(secondCheck).toBe(false);
      expect(firstAccount.username).toBe("nova");
      expect(secondAccount.username).toBe("nova");
      expect(firstUser.username).toBe("nova");
      expect(secondUser.username).toBe("nova");
      expect(await isLoginRevoked(SESSION, "cookie-value")).toBe(false);
      expect((await createPythonClient(IDENTITY).getAccount()).username).toBe("nova");
    });

    expect(mocks.requestJson).toHaveBeenCalledTimes(3);
  });

  it("enforces a shorter caller timeout without cancelling a parallel shared read", async () => {
    let resolveSession!: (value: { revoked: boolean }) => void;
    mocks.requestJson.mockImplementation(
      () =>
        new Promise<{ revoked: boolean }>((resolve) => {
          resolveSession = resolve;
        }),
    );

    const request = new Request("https://clashlens.example/dashboard");
    await runWithRequestCache(request, async () => {
      const fastCaller = isLoginRevoked(SESSION, "cookie-value", 25);
      const patientCaller = isLoginRevoked(SESSION, "cookie-value");

      await expect(fastCaller).rejects.toMatchObject({
        status: 503,
        payload: { error: "timeout" },
      });
      expect(await fastCaller.catch((cause) => cause)).toBeInstanceOf(PythonApiError);

      resolveSession({ revoked: false });
      expect(await patientCaller).toBe(false);
    });

    expect(mocks.requestJson).toHaveBeenCalledTimes(1);
  });

  it("never shares reads across POST mutations or across separate GET requests", async () => {
    mocks.requestJson.mockResolvedValue({ revoked: false });

    const postRequest = new Request("https://clashlens.example/logout", {
      method: "POST",
    });
    await runWithRequestCache(postRequest, async () => {
      await isLoginRevoked(SESSION, "cookie-value");
      await isLoginRevoked(SESSION, "cookie-value");
    });
    expect(mocks.requestJson).toHaveBeenCalledTimes(2);

    const firstGet = new Request("https://clashlens.example/dashboard");
    const secondGet = new Request("https://clashlens.example/dashboard");
    await runWithRequestCache(firstGet, () => isLoginRevoked(SESSION, "cookie-value"));
    await runWithRequestCache(secondGet, () => isLoginRevoked(SESSION, "cookie-value"));
    expect(mocks.requestJson).toHaveBeenCalledTimes(4);
  });
});
