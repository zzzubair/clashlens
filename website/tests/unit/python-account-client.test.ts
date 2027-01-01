import DOMAIN from "../../../testdata/w6-domain-contract.json";
import { CALENDAR } from "../fixtures/player-route-data";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const TEST_SECRET = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8";
const IDEMPOTENCY_KEY = "3be934b5-68fa-4741-8c7b-e03592e4ad70";
const IDENTITY = { provider: "google", providerSubject: "11223344556677889900" } as const;
const SUBJECT_B64URL = Buffer.from(IDENTITY.providerSubject, "utf8").toString(
  "base64url",
);
const GROUP_ID = "6c1e3f8a-2a44-4b7d-9c0e-1f2a3b4c5d6e";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function decodeBody(request: RequestInit): string {
  return new TextDecoder().decode(request.body as Uint8Array);
}

async function importClient() {
  const { createPythonClient } = await import("../../app/services/python.server");
  return createPythonClient(IDENTITY);
}

describe("server-only Python account client", () => {
  const savedEnvironment = {
    NODE_ENV: process.env.NODE_ENV,
    CLASHLENS_PYTHON_API_URL: process.env.CLASHLENS_PYTHON_API_URL,
    CLASHLENS_PYTHON_HMAC_SECRET_B64: process.env.CLASHLENS_PYTHON_HMAC_SECRET_B64,
    CLASHLENS_PYTHON_HMAC_SECRET_FILE: process.env.CLASHLENS_PYTHON_HMAC_SECRET_FILE,
  };

  beforeEach(() => {
    vi.resetModules();
    process.env.CLASHLENS_PYTHON_API_URL = "http://python-fixture.test/";
    process.env.NODE_ENV = "test";
    process.env.CLASHLENS_PYTHON_HMAC_SECRET_B64 = TEST_SECRET;
    delete process.env.CLASHLENS_PYTHON_HMAC_SECRET_FILE;
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    for (const [name, value] of Object.entries(savedEnvironment)) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
  });

  it("returns public profile search results without provider or private account data", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse({
          query: "nova",
          known_only: true,
          results: [],
          users: [
            {
              username: "nova88",
              display_name: "Nova",
              linked_player_count: 2,
              provider_subject: "private-subject",
              preferences: { timezone: "UTC" },
              saved_tags: ["#2PP"],
            },
          ],
        }),
      ),
    );
    const result = await (
      await import("../../app/services/players.server")
    ).searchPlayers("nova");
    expect(result.users).toEqual([
      { username: "nova88", displayName: "Nova", linkedPlayerCount: 2 },
    ]);
    expect(JSON.stringify(result)).not.toContain("private-subject");
    expect(JSON.stringify(result)).not.toContain("saved_tags");
  });

  it("rejects malformed public profile search results", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse({
          query: "nova",
          known_only: true,
          results: [],
          users: [
            { username: "../private", display_name: "Nova", linked_player_count: -1 },
          ],
        }),
      ),
    );
    await expect(
      (await import("../../app/services/players.server")).searchPlayers("nova"),
    ).rejects.toMatchObject({ status: 502 });
  });

  it("rejects search responses without public profile results", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          jsonResponse({ query: "nova", known_only: true, results: [] }),
        ),
    );
    await expect(
      (await import("../../app/services/players.server")).searchPlayers("nova"),
    ).rejects.toMatchObject({ status: 502 });
  });

  it("creates an account with the exact body, Google identity, and idempotency request ID", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse(
        {
          username: "nova88",
          display_name: "Nova",
          preferences: {},
          providers: ["google"],
        },
        201,
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(
      client.createAccount({ username: "Nova88", displayName: "Nova" }, IDEMPOTENCY_KEY),
    ).resolves.toEqual({
      username: "nova88",
      displayName: "Nova",
      preferences: {},
      providers: ["google"],
    });

    const [url, init] = fetchMock.mock.calls[0] as [URL, RequestInit];
    expect(url).toEqual(new URL("/v1/account", "http://python-fixture.test/"));
    expect(init.method).toBe("POST");
    expect(decodeBody(init)).toBe('{"username":"nova88","display_name":"Nova"}');
    const headers = new Headers(init.headers);
    expect(headers.get("content-type")).toBe("application/json");
    expect(headers.get("X-ClashLens-Provider")).toBe(
      Buffer.from("google", "utf8").toString("base64url"),
    );
    expect(headers.get("X-ClashLens-Provider-Subject")).toBe(SUBJECT_B64URL);
    expect(headers.get("X-ClashLens-Request-Id")).toBe(IDEMPOTENCY_KEY);
  });

  it("rejects invalid account names before contacting the service", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(
      client.createAccount({ username: "X!", displayName: "Nova" }, IDEMPOTENCY_KEY),
    ).rejects.toMatchObject({ status: 422, payload: { error: "invalid_request" } });
    await expect(
      client.createAccount({ username: "nova88", displayName: " " }, IDEMPOTENCY_KEY),
    ).rejects.toMatchObject({ status: 422, payload: { error: "invalid_request" } });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects a non-canonical idempotency UUID before signing or fetch", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(
      client.createAccount({ username: "nova88", displayName: "Nova" }, "not-a-uuid"),
    ).rejects.toMatchObject({
      status: 400,
      payload: { error: "invalid_input" },
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("propagates safe Python conflicts without echoing secrets", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse({ error: "username_unavailable" }, 409));
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(
      client.createAccount({ username: "nova88", displayName: "Nova" }, IDEMPOTENCY_KEY),
    ).rejects.toMatchObject({ status: 409, payload: { error: "username_unavailable" } });
  });

  it("reads and updates the account with signed identity headers", async () => {
    const account = {
      username: "nova88",
      display_name: "Nova",
      preferences: { theme: "dark" },
      providers: ["google"],
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(account))
      .mockResolvedValueOnce(jsonResponse({ ...account, display_name: "Nova Star" }));
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(client.getAccount()).resolves.toEqual({
      username: "nova88",
      displayName: "Nova",
      preferences: { theme: "dark" },
      providers: ["google"],
    });
    await expect(
      client.updateAccount(
        {
          username: "nova88",
          displayName: "Nova Star",
          preferences: { theme: "dark" },
        },
        IDEMPOTENCY_KEY,
      ),
    ).resolves.toMatchObject({ displayName: "Nova Star" });

    const [getUrl, getInit] = fetchMock.mock.calls[0] as [URL, RequestInit];
    expect(getUrl).toEqual(new URL("/v1/account", "http://python-fixture.test/"));
    expect(getInit.method).toBe("GET");
    expect(new Headers(getInit.headers).get("X-ClashLens-Provider-Subject")).toBe(
      SUBJECT_B64URL,
    );
    const [patchUrl, patchInit] = fetchMock.mock.calls[1] as [URL, RequestInit];
    expect(patchUrl).toEqual(new URL("/v1/account", "http://python-fixture.test/"));
    expect(patchInit.method).toBe("PATCH");
    expect(decodeBody(patchInit)).toBe(
      '{"username":"nova88","display_name":"Nova Star","preferences":{"theme":"dark"}}',
    );
  });

  it("reads the signed-in Clasher's place, and none when no player of theirs is on the board", async () => {
    const answers = [
      { kind: "own-place", tag: "#2PP", rank: 101 },
      { kind: "own-place", tag: null, rank: null },
      { kind: "own-place", tag: "#2PP", rank: null },
    ];
    const fetchMock = vi.fn(async () => jsonResponse(answers.shift()));
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();
    await expect(client.getOwnPlace()).resolves.toEqual({ tag: "#2PP", rank: 101 });
    await expect(client.getOwnPlace()).resolves.toBeNull();
    await expect(client.getOwnPlace()).rejects.toMatchObject({ status: 502 });
    const [url, init] = fetchMock.mock.calls[0] as unknown as [URL, RequestInit];
    expect(url.pathname).toBe("/v1/account/place");
    expect(new Headers(init.headers).get("x-clashlens-provider-subject")).toBe(
      SUBJECT_B64URL,
    );
  });

  it("gives up on an unanswered account read at the navigation client's shorter limit", async () => {
    // Python never answers: the read ends only when its own time limit passes.
    vi.stubGlobal(
      "fetch",
      vi.fn(
        (_url: URL, init: RequestInit) =>
          new Promise((_resolve, reject) =>
            init.signal!.addEventListener("abort", () => reject(init.signal!.reason)),
          ),
      ),
    );
    const { createPythonClient } = await import("../../app/services/python.server");
    const started = Date.now();

    await expect(
      createPythonClient(IDENTITY, { accountReadTimeoutMs: 250 }).getAccount(),
    ).rejects.toMatchObject({ status: 503, payload: { error: "timeout" } });
    // Well inside the 5 seconds every other request is allowed.
    expect(Date.now() - started).toBeLessThan(2_000);
  });

  it("rejects oversized preferences before contacting the service", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(
      client.updateAccount(
        {
          username: "nova88",
          displayName: "Nova",
          preferences: { padding: "x".repeat(5000) },
        },
        IDEMPOTENCY_KEY,
      ),
    ).rejects.toMatchObject({ status: 422, payload: { error: "invalid_request" } });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("lists, creates, updates, and deletes groups with exact payloads", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse({
          calendar: CALENDAR,
          limits: DOMAIN.groups,
          season: "1791176400",
          groups: [
            {
              group_id: GROUP_ID,
              name: "Favorites",
              tags: ["#2PP"],
              players: [{ tag: "#2PP", name: "Nova", trophies: 5400, state: "tracking" }],
              created_at: "2026-10-01T10:00:00+00:00",
            },
          ],
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({ group_id: GROUP_ID, name: "Favorites", tags: [] }, 201),
      )
      .mockResolvedValueOnce(
        jsonResponse({ group_id: GROUP_ID, name: "Favorites", tags: ["#2PP"] }),
      )
      .mockResolvedValueOnce(jsonResponse({ deleted: true, group_id: GROUP_ID }));
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(client.listGroups()).resolves.toEqual({
      calendar: CALENDAR,
      limits: DOMAIN.groups,
      season: "1791176400",
      groups: [
        {
          groupId: GROUP_ID,
          name: "Favorites",
          tags: ["#2PP"],
          players: [
            {
              tag: "#2PP",
              name: "Nova",
              trophies: 5400,
              seasonResetPending: false,
              state: "tracking",
            },
          ],
          createdAt: "2026-10-01T10:00:00+00:00",
        },
      ],
    });
    await expect(
      client.createGroup({ name: "Favorites" }, IDEMPOTENCY_KEY),
    ).resolves.toMatchObject({ groupId: GROUP_ID });
    await expect(
      client.updateGroup(GROUP_ID, { name: "Favorites" }, IDEMPOTENCY_KEY),
    ).resolves.toMatchObject({ groupId: GROUP_ID });
    await expect(client.deleteGroup(GROUP_ID, IDEMPOTENCY_KEY)).resolves.toEqual({
      groupId: GROUP_ID,
      deleted: true,
    });

    const [createUrl, createInit] = fetchMock.mock.calls[1] as [URL, RequestInit];
    expect(createUrl).toEqual(
      new URL("/v1/account/groups", "http://python-fixture.test/"),
    );
    expect(createInit.method).toBe("POST");
    // Players join one at a time, so neither call sends or replaces them.
    expect(decodeBody(createInit)).toBe('{"name":"Favorites"}');
    const [updateUrl, updateInit] = fetchMock.mock.calls[2] as [URL, RequestInit];
    expect(updateUrl).toEqual(
      new URL(`/v1/account/groups/${GROUP_ID}`, "http://python-fixture.test/"),
    );
    expect(updateInit.method).toBe("PATCH");
    expect(decodeBody(updateInit)).toBe('{"name":"Favorites"}');
    const [deleteUrl, deleteInit] = fetchMock.mock.calls[3] as [URL, RequestInit];
    expect(deleteUrl).toEqual(
      new URL(`/v1/account/groups/${GROUP_ID}`, "http://python-fixture.test/"),
    );
    expect(deleteInit.method).toBe("DELETE");
  });

  it("rejects non-canonical group IDs and invalid group input locally", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(client.deleteGroup("not-a-uuid", IDEMPOTENCY_KEY)).rejects.toMatchObject(
      {
        status: 400,
        payload: { error: "invalid_input" },
      },
    );
    await expect(
      client.createGroup({ name: " " }, IDEMPOTENCY_KEY),
    ).rejects.toMatchObject({ status: 422, payload: { error: "invalid_request" } });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("adds and removes one group player and checks a tag through the player lookup", async () => {
    const added = { tag: "#2PP", name: "Nova", trophies: 5400, state: "tracking" };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ group_id: GROUP_ID, ...added }))
      .mockResolvedValueOnce(
        jsonResponse({ group_id: GROUP_ID, tag: "#2PP", removed: true }),
      )
      .mockResolvedValueOnce(jsonResponse({ tag: "#2QQ", state: "unknown" }))
      .mockResolvedValueOnce(jsonResponse({ tag: "#2QQ", state: "checking" }))
      .mockResolvedValueOnce(jsonResponse({ tag: "#2QQ", state: "not_found" }));
    vi.stubGlobal("fetch", fetchMock);
    const players = await import("../../app/services/group-players.server");

    await expect(
      players.addGroupPlayer(IDENTITY, GROUP_ID, "#2PP", IDEMPOTENCY_KEY),
    ).resolves.toEqual({ ...added, seasonResetPending: false });
    await players.removeGroupPlayer(IDENTITY, GROUP_ID, "#2PP", IDEMPOTENCY_KEY);
    const sleep = vi.fn(async () => undefined);
    await expect(players.checkPlayerTag("203.0.113.9", "#2QQ", sleep)).resolves.toEqual({
      tag: "#2QQ",
      state: "not_found",
    });

    const calls = fetchMock.mock.calls as [URL, RequestInit][];
    expect(calls[0][0]).toEqual(
      new URL(`/v1/account/groups/${GROUP_ID}/players`, "http://python-fixture.test/"),
    );
    expect(calls[0][1].method).toBe("POST");
    expect(decodeBody(calls[0][1])).toBe('{"tag":"#2PP"}');
    expect(calls[1][0]).toEqual(
      new URL(
        `/v1/account/groups/${GROUP_ID}/players/%232PP`,
        "http://python-fixture.test/",
      ),
    );
    expect(calls[1][1].method).toBe("DELETE");
    // An unchecked tag starts one lookup, then waits for the answer.
    expect(calls.slice(2).map(([, init]) => init.method)).toEqual(["GET", "POST", "GET"]);
    expect(sleep).toHaveBeenCalledTimes(1);
  });

  it("reads the account summary", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse({
        username: "nova88",
        display_name: "Nova",
        verified_players: [{ tag: "#2PP", name: "Nova" }],
        default_player: null,
        next_default_player: null,
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(client.getAccountSummary()).resolves.toEqual({
      username: "nova88",
      displayName: "Nova",
      verifiedPlayers: [{ tag: "#2PP", name: "Nova" }],
      defaultPlayer: null,
      nextDefaultPlayer: null,
    });
  });

  it("reads a public user anonymously with no provider identity", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse({
        username: "nova88",
        display_name: "Nova",
        verified_players: [],
        calendar: CALENDAR,
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      (await import("../../app/services/public-user.server")).getPublicUser("Nova88"),
    ).resolves.toEqual({
      username: "nova88",
      displayName: "Nova",
      verifiedPlayers: [],
      calendar: CALENDAR,
    });
    const [url, init] = fetchMock.mock.calls[0] as [URL, RequestInit];
    expect(url).toEqual(new URL("/v1/users/nova88", "http://python-fixture.test/"));
    expect(init.method).toBe("GET");
    expect(new Headers(init.headers).get("X-ClashLens-Provider")).toBe("");
    expect(new Headers(init.headers).get("X-ClashLens-Provider-Subject")).toBe("");
  });

  it("rejects an invalid public username before contacting the service", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      (await import("../../app/services/public-user.server")).getPublicUser("X!"),
    ).rejects.toMatchObject({
      status: 404,
      payload: { error: "user_not_found" },
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("verifies a player token with the exact token body and maps outcomes", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ status: "linked", tag: "#2PP" }))
      .mockResolvedValueOnce(jsonResponse({ status: "in_progress" }, 202))
      .mockResolvedValueOnce(jsonResponse({ status: "invalid_token", tag: "#2PP" }, 401))
      .mockResolvedValueOnce(
        jsonResponse(
          {
            status: "support_required",
            tag: "#2PP",
            verification_request_id: IDEMPOTENCY_KEY,
          },
          409,
        ),
      );
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(
      client.verifyPlayerToken("#2PP", "player-token-123", IDEMPOTENCY_KEY),
    ).resolves.toEqual({ status: "linked", tag: "#2PP" });
    await expect(
      client.verifyPlayerToken("#2PP", "player-token-123", IDEMPOTENCY_KEY),
    ).resolves.toEqual({ status: "in_progress" });
    await expect(
      client.verifyPlayerToken("#2PP", "player-token-123", IDEMPOTENCY_KEY),
    ).resolves.toEqual({ status: "invalid_token", tag: "#2PP" });
    await expect(
      client.verifyPlayerToken("#2PP", "player-token-123", IDEMPOTENCY_KEY),
    ).resolves.toEqual({
      status: "support_required",
      tag: "#2PP",
      verificationRequestId: IDEMPOTENCY_KEY,
    });

    const [url, init] = fetchMock.mock.calls[0] as [URL, RequestInit];
    expect(url).toEqual(
      new URL("/v1/players/%232PP/verifytoken", "http://python-fixture.test/"),
    );
    expect(init.method).toBe("POST");
    expect(decodeBody(init)).toBe('{"token":"player-token-123"}');
    expect(new Headers(init.headers).get("X-ClashLens-Request-Id")).toBe(IDEMPOTENCY_KEY);
  });

  it("throws for protocol-level verification errors but maps outcome statuses", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ error: "service_unavailable" }, 503))
      .mockResolvedValueOnce(
        jsonResponse({ status: "verification_unavailable", tag: "#2PP" }, 503),
      )
      .mockResolvedValueOnce(jsonResponse({ error: "invalid_request" }, 422));
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(
      client.verifyPlayerToken("#2PP", "token", IDEMPOTENCY_KEY),
    ).rejects.toMatchObject({ status: 503, payload: { error: "service_unavailable" } });
    await expect(
      client.verifyPlayerToken("#2PP", "token", IDEMPOTENCY_KEY),
    ).resolves.toEqual({ status: "verification_unavailable", tag: "#2PP" });
    await expect(
      client.verifyPlayerToken("#2PP", "token", IDEMPOTENCY_KEY),
    ).rejects.toMatchObject({ status: 422, payload: { error: "invalid_request" } });
  });

  it("never leaks the verification token in thrown errors", async () => {
    const secretToken = "supersecret-token-9876543210";
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse({ error: "invalid_request" }, 422));
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    const oversized = "x".repeat(513);
    await expect(
      client.verifyPlayerToken("#2PP", oversized, IDEMPOTENCY_KEY),
    ).rejects.toMatchObject({ status: 422, payload: { error: "invalid_request" } });
    await expect(
      client.verifyPlayerToken("#2PP", "has space", IDEMPOTENCY_KEY),
    ).rejects.toMatchObject({ status: 422, payload: { error: "invalid_request" } });

    const { PythonApiError } = await import("../../app/services/python-response.server");
    await expect(
      client.verifyPlayerToken("#2PP", secretToken, IDEMPOTENCY_KEY),
    ).rejects.toSatisfy((error: unknown) => {
      expect(error).toBeInstanceOf(PythonApiError);
      expect(error).toMatchObject({ status: 422, payload: { error: "invalid_request" } });
      expect(JSON.stringify(error)).not.toContain(secretToken);
      expect(JSON.stringify(error)).not.toContain("x".repeat(50));
      return true;
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("rejects malformed account payloads as safe 502 errors", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ username: "nova88" }))
      .mockResolvedValueOnce(jsonResponse({ groups: [{ group_id: "not-a-group" }] }))
      .mockResolvedValueOnce(jsonResponse({ status: "linked" }));
    vi.stubGlobal("fetch", fetchMock);
    const client = await importClient();

    await expect(client.getAccount()).rejects.toMatchObject({
      status: 502,
      payload: { error: "malformed" },
    });
    await expect(client.listGroups()).rejects.toMatchObject({
      status: 502,
      payload: { error: "malformed" },
    });
    await expect(
      client.verifyPlayerToken("#2PP", "token", IDEMPOTENCY_KEY),
    ).rejects.toMatchObject({ status: 502, payload: { error: "malformed" } });
  });

  it("unlinks a player, or names the crews its owner hands over first", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ unlinked: "#2PP" }))
      .mockResolvedValueOnce(
        jsonResponse(
          {
            error: "owner_must_hand_over",
            crews: [{ crew_id: GROUP_ID, name: "Night Owls" }],
          },
          409,
        ),
      )
      .mockResolvedValueOnce(jsonResponse({ error: "player_not_verified" }, 404));
    vi.stubGlobal("fetch", fetchMock);
    const { unlinkPlayer } = await import("../../app/services/unlink-player.server");

    await expect(unlinkPlayer(IDENTITY, "#2PP", IDEMPOTENCY_KEY)).resolves.toEqual([]);
    const [url, init] = fetchMock.mock.calls[0] as [URL, RequestInit];
    expect(url).toEqual(
      new URL("/v1/account/players/%232PP", "http://python-fixture.test/"),
    );
    expect(init.method).toBe("DELETE");
    expect(new Headers(init.headers).get("X-ClashLens-Request-Id")).toBe(IDEMPOTENCY_KEY);
    await expect(unlinkPlayer(IDENTITY, "#2PP", IDEMPOTENCY_KEY)).resolves.toEqual([
      { crewId: GROUP_ID, name: "Night Owls" },
    ]);
    await expect(unlinkPlayer(IDENTITY, "#2PP", IDEMPOTENCY_KEY)).rejects.toMatchObject({
      status: 404,
      payload: { error: "player_not_verified" },
    });
  });

  it("rejects account operations without a Google identity", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { createPythonClient } = await import("../../app/services/python.server");

    await expect(createPythonClient().getAccount()).rejects.toMatchObject({
      status: 403,
      payload: { error: "forbidden" },
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects an unbounded provider identity at client creation", async () => {
    vi.stubGlobal("fetch", vi.fn());
    const { createPythonClient } = await import("../../app/services/python.server");
    expect(() =>
      createPythonClient({ provider: "google", providerSubject: "bad subject" }),
    ).toThrow("account client requires a bounded provider identity");
  });
});
