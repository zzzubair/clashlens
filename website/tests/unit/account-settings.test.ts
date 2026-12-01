import { createElement } from "react";
import { renderToString } from "react-dom/server";
import {
  createMemoryRouter,
  createStaticHandler,
  RouterProvider,
  createStaticRouter,
  redirect,
  StaticRouterProvider,
  type RouteObject,
} from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { loader as movedLoader } from "../../app/routes/account.moved";
import {
  action as unlinkAction,
  loader as unlinkLoader,
} from "../../app/pages/data/unlink.server";
import UnlinkRoute from "../../app/pages/unlink";
import {
  action as settingsAction,
  loader as settingsLoader,
} from "../../app/pages/data/settings.server";
import SettingsRoute from "../../app/pages/settings";
import {
  createLoginCookieValue,
  createLoginSessionBinding,
  LOGIN_COOKIE_NAME,
} from "../../app/server/auth-cookies.server";
import { loadWebsiteConfig, type WebsiteConfig } from "../../app/server/config.server";
import { PythonApiError } from "../../app/services/python-response.server";

const mocks = vi.hoisted(() => ({
  getWebsiteConfig: vi.fn(),
  requireLogin: vi.fn(),
  createPythonClient: vi.fn(),
  startProviderAuthorization: vi.fn(),
  unlinkPlayer: vi.fn(),
  listCrews: vi.fn(),
}));

vi.mock("../../app/server/config.server", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../app/server/config.server")>();
  return { ...actual, getWebsiteConfig: mocks.getWebsiteConfig };
});

vi.mock("../../app/server/auth-guard.server", () => ({
  requireLogin: mocks.requireLogin,
}));

vi.mock("../../app/server/provider-start.server", () => ({
  startProviderAuthorization: mocks.startProviderAuthorization,
}));

vi.mock("../../app/services/python.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/python.server")>();
  return { ...actual, createPythonClient: mocks.createPythonClient };
});

vi.mock("../../app/services/unlink-player.server", () => ({
  unlinkPlayer: mocks.unlinkPlayer,
}));

vi.mock("../../app/services/crews.server", () => ({
  listCrews: mocks.listCrews,
}));

const ORIGIN = "https://clashlens.example";
const IDENTITY = { provider: "google", providerSubject: "11223344556677889900" } as const;
const KEY = "3be934b5-68fa-4741-8c7b-e03592e4ad70";
const ACCOUNT = {
  username: "nova88",
  displayName: "Nova",
  preferences: { theme: "dark" },
  providers: ["google"],
};
const SUMMARY = {
  username: "nova88",
  displayName: "Nova",
  verifiedPlayers: [
    { tag: "#2PP", name: "Nova" },
    { tag: "#8PY", name: null },
  ],
  defaultPlayer: "#8PY",
  nextDefaultPlayer: "#2PP",
};

let config: WebsiteConfig;
let client: {
  getAccount: ReturnType<typeof vi.fn>;
  getAccountSummary: ReturnType<typeof vi.fn>;
  updateAccount: ReturnType<typeof vi.fn>;
  setDefaultPlayer: ReturnType<typeof vi.fn>;
};

beforeEach(() => {
  vi.clearAllMocks();
  config = loadWebsiteConfig({
    NODE_ENV: "test",
    CLASHLENS_LOGIN_ENABLED: "true",
    CLASHLENS_PUBLIC_ORIGIN: ORIGIN,
    CLASHLENS_GOOGLE_CLIENT_ID: "test-client.apps.googleusercontent.com",
    CLASHLENS_GOOGLE_CLIENT_SECRET: "test-client-secret",
    CLASHLENS_DISCORD_CLIENT_ID: "1234567890123456789",
    CLASHLENS_DISCORD_CLIENT_SECRET: "discord-test-secret",
    CLASHLENS_LOGIN_SECRET_B64: "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
  });
  mocks.getWebsiteConfig.mockReturnValue(config);
  mocks.requireLogin.mockResolvedValue(IDENTITY);
  client = {
    getAccount: vi.fn(async () => ({ ...ACCOUNT })),
    getAccountSummary: vi.fn(async () => ({ ...SUMMARY })),
    updateAccount: vi.fn(async () => ({ ...ACCOUNT })),
    setDefaultPlayer: vi.fn(async () => undefined),
  };
  mocks.createPythonClient.mockReturnValue(client);
  mocks.startProviderAuthorization.mockResolvedValue(
    new Response(null, {
      status: 302,
      headers: { Location: "https://provider.example" },
    }),
  );
  mocks.unlinkPlayer.mockResolvedValue([]);
  mocks.listCrews.mockResolvedValue({ crews: [], maxCrews: 5 });
});

function post(path: string, fields: Record<string, string>, headers = {}): Request {
  return new Request(`${ORIGIN}${path}`, {
    method: "POST",
    headers: {
      "content-type": "application/x-www-form-urlencoded",
      Origin: ORIGIN,
      ...headers,
    },
    body: new URLSearchParams(fields).toString(),
  });
}

/** The page as a browser gets it after `request`, a GET or a form POST. */
async function render(route: RouteObject, request: Request): Promise<string> {
  const handler = createStaticHandler([route]);
  const context = await handler.query(request);
  if (context instanceof Response) throw context;
  return renderToString(
    createElement(StaticRouterProvider, {
      router: createStaticRouter(handler.dataRoutes, context),
      context,
      hydrate: false,
    }),
  )
    .replaceAll("<!-- -->", "")
    .replaceAll(' data-discover="true"', "");
}

const settingsPage = {
  path: "/account/settings",
  Component: SettingsRoute,
  loader: settingsLoader as never,
  action: settingsAction as never,
};

function settings(search = ""): Promise<string> {
  return render(settingsPage, new Request(`${ORIGIN}/account/settings${search}`));
}

function location(thrown: unknown): string | null {
  expect(thrown).toBeInstanceOf(Response);
  return (thrown as Response).headers.get("Location");
}

/** Settings while a form with `fields` is still waiting for its answer. */
async function sending(
  path: string,
  Component: () => unknown,
  fields: Record<string, string>,
) {
  const router = createMemoryRouter(
    [
      {
        path,
        Component: Component as never,
        loader: settingsLoader as never,
        action: () => new Promise(() => {}),
      },
    ],
    { initialEntries: [path] },
  );
  await vi.waitFor(() => expect(router.state.initialized).toBe(true));
  const formData = new FormData();
  for (const [name, value] of Object.entries(fields)) formData.set(name, value);
  void router.navigate(path, { formMethod: "post", formData });
  await vi.waitFor(() => expect(router.state.navigation.state).toBe("submitting"));
  return renderToString(createElement(RouterProvider, { router })).replaceAll(
    "<!-- -->",
    "",
  );
}

describe("Settings", () => {
  it("greys out only the sign-in button that was pressed while its handoff starts", async () => {
    const html = await sending("/account/settings", SettingsRoute, {
      intent: "link",
      provider: "discord",
    });
    expect(html.match(/<button[^>]*disabled=""[^>]*>[^<]*/g)).toEqual([
      expect.stringMatching(/>Disconnect$/),
      expect.stringMatching(/>Opening Discord…$/),
    ]);
  });

  it("keeps Save busy and the rejected name's warning away until the saved name loads", async () => {
    let reads = 0;
    let saves = 0;
    const router = createMemoryRouter(
      [
        {
          path: "/account/settings",
          Component: SettingsRoute as never,
          // The first page and the re-read after the rejected name answer;
          // the read after the successful save is held.
          loader: ((args: never) =>
            reads++ < 2 ? settingsLoader(args) : new Promise(() => {})) as never,
          action: () =>
            saves++ === 0
              ? {
                  idempotencyKey: "retry",
                  displayName: "N".repeat(81),
                  displayNameError: "Use 80 characters or fewer.",
                  error: null,
                }
              : redirect("/account/settings?saved=name"),
        },
      ],
      { initialEntries: ["/account/settings"] },
    );
    await vi.waitFor(() => expect(router.state.initialized).toBe(true));
    const save = (displayName: string) => {
      const formData = new FormData();
      formData.set("intent", "display-name");
      formData.set("idempotencyKey", "retry");
      formData.set("displayName", displayName);
      return router.navigate("/account/settings", { formMethod: "post", formData });
    };
    const page = () =>
      renderToString(createElement(RouterProvider, { router })).replaceAll(
        "<!-- -->",
        "",
      );

    await save("N".repeat(81));
    expect(page()).toContain("Use 80 characters or fewer.");

    void save("Nova Prime");
    await vi.waitFor(() => expect(router.state.navigation.state).toBe("loading"));
    const html = page();
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Saving…<\/button>/);
    expect(html).not.toContain("Use 80 characters or fewer.");
  });

  it("says Disconnecting on the sign-in being removed, not Opening", async () => {
    client.getAccount.mockResolvedValue({
      ...ACCOUNT,
      providers: ["google", "discord"],
    });
    const html = await sending("/account/settings", SettingsRoute, {
      intent: "unlink",
      provider: "google",
    });
    expect(html.match(/<button[^>]*disabled=""[^>]*>[^<]*/g)).toEqual([
      expect.stringMatching(/>Disconnecting…$/),
    ]);
  });

  it.each([403, 404])("sends an account not set up yet (%s) to setup", async (status) => {
    client.getAccount.mockRejectedValue(
      new PythonApiError(status, { error: "account_not_found" }),
    );
    await expect(settings()).rejects.toSatisfy(
      (thrown) => location(thrown) === "/account/setup",
    );
  });

  it("shows a read failure with Try again, then recovers", async () => {
    client.getAccountSummary.mockRejectedValueOnce(
      new PythonApiError(503, { error: "unavailable" }),
    );
    const failed = await settings();
    expect(failed).toContain("Your settings could not be loaded.");
    expect(failed).toContain('<a href="/account/settings">Try again</a>');
    expect(failed).not.toContain('name="displayName"');
    expect(await settings()).toContain('name="displayName"');
  });

  it("saves the display name, keeping the username and preferences", async () => {
    const response = (await settingsAction({
      request: post("/account/settings", {
        intent: "display-name",
        displayName: "  Nova Nova ",
        idempotencyKey: KEY,
      }),
    } as never)) as Response;
    expect(response.headers.get("Location")).toBe("/account/settings?saved=name");
    expect(client.updateAccount).toHaveBeenCalledWith(
      { username: "nova88", displayName: "Nova Nova", preferences: { theme: "dark" } },
      KEY,
    );
  });

  it("keeps a refused name in the box with the reason beside it", async () => {
    const html = await render(
      settingsPage,
      post("/account/settings", {
        intent: "display-name",
        displayName: "FuckYou",
        idempotencyKey: KEY,
      }),
    );
    expect(html).toContain('value="FuckYou"');
    expect(html).toContain('aria-invalid="true"');
    expect(html).toContain("Choose a different display name.");
    expect(html).not.toContain("saved-line");
    expect(client.updateAccount).not.toHaveBeenCalled();

    client.updateAccount.mockRejectedValue(
      new PythonApiError(503, { error: "unavailable" }),
    );
    const failed = await render(
      settingsPage,
      post("/account/settings", {
        intent: "display-name",
        displayName: "New name",
        idempotencyKey: KEY,
      }),
    );
    expect(failed).toContain('value="New name"');
    expect(failed).toContain('role="alert"');
  });

  it.each([
    { fails: false, saved: "default" },
    { fails: true, saved: "default-failed" },
  ])("chooses the default player and says $saved", async ({ fails, saved }) => {
    if (fails) client.setDefaultPlayer.mockRejectedValue(new PythonApiError(404, {}));
    const response = (await settingsAction({
      request: post("/account/settings", {
        intent: "default-player",
        tag: "#2PP",
        idempotencyKey: KEY,
      }),
    } as never)) as Response;
    expect(client.setDefaultPlayer).toHaveBeenCalledWith("#2PP", KEY);
    expect(response.headers.get("Location")).toBe(`/account/settings?saved=${saved}`);
  });

  it("starts connecting or disconnecting only from this site, bound to the login", async () => {
    const cookie = createLoginCookieValue(IDENTITY, config.loginSecret, Date.now());
    const fields = { intent: "unlink", provider: "google", idempotencyKey: KEY };
    const started = (await settingsAction({
      request: post("/account/settings", fields, {
        cookie: `${LOGIN_COOKIE_NAME}=${cookie}`,
      }),
    } as never)) as Response;
    expect(started.status).toBe(302);
    expect(mocks.startProviderAuthorization).toHaveBeenCalledWith(
      config,
      "google",
      "unlink",
      "/account/settings",
      createLoginSessionBinding(cookie),
    );

    mocks.startProviderAuthorization.mockClear();
    const hostile = (await settingsAction({
      request: post("/account/settings", fields, { Origin: "https://evil.example" }),
    } as never)) as Response;
    expect(hostile.status).toBe(403);
    const unknown = (await settingsAction({
      request: post("/account/settings", { ...fields, provider: "github" }),
    } as never)) as Response;
    expect(unknown.status).toBe(400);
    const noKey = (await settingsAction({
      request: post("/account/settings", { ...fields, idempotencyKey: "" }),
    } as never)) as Response;
    expect(noKey.status).toBe(400);
    expect(mocks.startProviderAuthorization).not.toHaveBeenCalled();
    expect(client.updateAccount).not.toHaveBeenCalled();
  });

  it("sends the old Edit profile and Sign-in connections pages to Settings", () => {
    expect(() => movedLoader()).toThrow();
    try {
      movedLoader();
    } catch (thrown) {
      expect(location(thrown)).toBe("/account/settings");
    }
  });
});

describe("Unlink player", () => {
  const unlinkPage = {
    path: "/account/players/:tag/unlink",
    Component: UnlinkRoute,
    loader: unlinkLoader as never,
    action: unlinkAction as never,
  };
  const path = "/account/players/%232PP/unlink";

  it("sends a player that isn't theirs back to Settings", async () => {
    await expect(
      render(unlinkPage, new Request(`${ORIGIN}/account/players/%239QQ/unlink`)),
    ).rejects.toSatisfy((thrown) => location(thrown) === "/account/settings");
  });

  it("unlinks it and says so on Settings", async () => {
    const response = (await unlinkAction({
      params: { tag: "#2PP" },
      request: post(path, { idempotencyKey: KEY }),
    } as never)) as Response;
    expect(mocks.unlinkPlayer).toHaveBeenCalledWith(IDENTITY, "#2PP", KEY);
    expect(response.headers.get("Location")).toBe(
      "/account/settings?saved=unlinked&tag=%232PP",
    );
  });

  it("goes back to Settings when the player was already unlinked", async () => {
    mocks.unlinkPlayer.mockRejectedValue(
      new PythonApiError(404, { error: "player_not_verified" }),
    );
    await expect(
      unlinkAction({
        params: { tag: "#2PP" },
        request: post(path, { idempotencyKey: KEY }),
      } as never),
    ).rejects.toSatisfy((thrown) => location(thrown) === "/account/settings");
  });

  it("refuses another site, a missing key or a bad tag before unlinking", async () => {
    const hostile = (await unlinkAction({
      params: { tag: "#2PP" },
      request: post(path, { idempotencyKey: KEY }, { Origin: "https://evil.example" }),
    } as never)) as Response;
    expect(hostile.status).toBe(403);
    const noKey = (await unlinkAction({
      params: { tag: "#2PP" },
      request: post(path, { idempotencyKey: "nope" }),
    } as never)) as Response;
    expect(noKey.status).toBe(400);
    const badTag = (await unlinkAction({
      params: { tag: "not a tag" },
      request: post(path, { idempotencyKey: KEY }),
    } as never)) as Response;
    expect(badTag.status).toBe(400);
    expect(mocks.unlinkPlayer).not.toHaveBeenCalled();
  });
});

describe("Settings and Unlink data", () => {
  type Loaded<T> = { data: T; init: { status?: number } | null };
  const settingsData = async (search = "") =>
    (await settingsLoader({
      request: new Request(`${ORIGIN}/account/settings${search}`),
    } as never)) as unknown as Loaded<{
      players: unknown[];
      defaultPlayer: string | null;
      providers: string[];
      saved: { text: string; failed: boolean } | null;
    }>;
  const unlinkPath = "/account/players/%232PP/unlink";
  const unlinkData = async (tag = "#2PP") =>
    (
      (await unlinkLoader({
        request: new Request(
          `${ORIGIN}/account/players/${encodeURIComponent(tag)}/unlink`,
        ),
        params: { tag },
      } as never)) as unknown as Loaded<{
        player: { tag: string };
        nextDefault: { tag: string } | null;
        handOver: { crewId: string; name: string }[];
      }>
    ).data;
  const NIGHT_OWLS = {
    crewId: "6c1e3f8a-2a44-4b7d-9c0e-1f2a3b4c5d6e",
    name: "Night Owls",
  };
  const DAY_HAWKS = { crewId: "0d3f9a1c-5b2e-4c7a-8f6d-2e1b0a9c8d7e", name: "Day Hawks" };

  it("reads the Clash players, the default and each sign-in, and nothing of the login", async () => {
    const { data } = await settingsData();
    expect(data).toMatchObject({
      players: SUMMARY.verifiedPlayers,
      defaultPlayer: "#8PY",
      providers: ["google"],
      saved: null,
    });
    expect(JSON.stringify(data)).not.toContain(IDENTITY.providerSubject);
  });

  it.each([
    ["?saved=name", "Display name saved."],
    ["?saved=default", "Default player saved."],
    ["?saved=unlinked&tag=%232PP", "#2PP unlinked."],
    ["?saved=unlinked&tag=nonsense", "Player unlinked."],
    ["?saved=google-connected", "Google connected."],
    ["?saved=discord-disconnected", "Discord disconnected."],
  ])("says what %s saved in one line", async (search, text) => {
    expect((await settingsData(search)).data.saved).toEqual({ text, failed: false });
  });

  it("says a failed default save failed, and ignores unknown words", async () => {
    expect((await settingsData("?saved=default-failed")).data.saved).toEqual({
      text: "The default player could not be saved. Try again.",
      failed: true,
    });
    expect((await settingsData("?saved=<b>hi</b>")).data.saved).toBeNull();
  });

  it("names the player /stats uses instead only when the default is unlinked", async () => {
    expect((await unlinkData("#2PP")).nextDefault).toBeNull();
    expect((await unlinkData("#8PY")).nextDefault).toEqual({ tag: "#2PP", name: "Nova" });
    client.getAccountSummary.mockResolvedValue({
      ...SUMMARY,
      verifiedPlayers: [{ tag: "#8PY", name: null }],
      nextDefaultPlayer: null,
    });
    expect((await unlinkData("#8PY")).nextDefault).toBeNull();
    client.getAccountSummary.mockResolvedValue({ ...SUMMARY, nextDefaultPlayer: null });
    expect((await unlinkData("#8PY")).nextDefault).toBeNull();
    expect(mocks.unlinkPlayer).not.toHaveBeenCalled();
  });

  it("names the crews to hand over first, only those where it is the owner's only player", async () => {
    vi.stubEnv("CLASHLENS_CREWS_ENABLED", "true");
    const crew = { size: 10, used: 2 };
    mocks.listCrews.mockResolvedValue({
      crews: [
        { ...NIGHT_OWLS, ...crew, role: "owner", myTags: ["#2PP"] },
        { ...DAY_HAWKS, ...crew, role: "owner", myTags: ["#2PP", "#8PY"] },
        { crewId: KEY, name: "Guests", ...crew, role: "member", myTags: ["#2PP"] },
      ],
      maxCrews: 5,
    });
    try {
      expect((await unlinkData()).handOver).toEqual([NIGHT_OWLS]);
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it("says which crews to hand over when unlinking is refused at submit time", async () => {
    mocks.unlinkPlayer.mockResolvedValue([NIGHT_OWLS, DAY_HAWKS]);
    const refused = (await unlinkAction({
      params: { tag: "#2PP" },
      request: post(unlinkPath, { idempotencyKey: KEY }),
    } as never)) as unknown as Loaded<{ handOver: unknown[] }>;
    expect(mocks.unlinkPlayer).toHaveBeenCalledWith(IDENTITY, "#2PP", KEY);
    expect(refused.init?.status).toBe(409);
    expect(refused.data.handOver).toEqual([NIGHT_OWLS, DAY_HAWKS]);
  });

  it("gives a fresh key when unlinking fails", async () => {
    mocks.unlinkPlayer.mockRejectedValue(
      new PythonApiError(503, { error: "unavailable" }),
    );
    const failed = (await unlinkAction({
      params: { tag: "#2PP" },
      request: post(unlinkPath, { idempotencyKey: KEY }),
    } as never)) as unknown as Loaded<{ idempotencyKey: string }>;
    expect(failed.init?.status).toBe(503);
    expect(failed.data.idempotencyKey).toMatch(/^[0-9a-f-]{36}$/);
    expect(failed.data.idempotencyKey).not.toBe(KEY);
  });
});
