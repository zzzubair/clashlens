import { loginConfig } from "../fixtures/login-config";
vi.mock("../../app/services/python-transport.server", () => ({
  requestJson: mocks.requestJson,
}));
import { createElement } from "react";
import { renderToString } from "react-dom/server";
import {
  createMemoryRouter,
  createStaticHandler,
  RouterProvider,
  createStaticRouter,
  StaticRouterProvider,
} from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  getWebsiteConfig: vi.fn(),
  requireLogin: vi.fn(),
  createPythonClient: vi.fn(),
  getAttackAlerts: vi.fn(),
  setAttackAlert: vi.fn(),
  requestJson: vi.fn(),
  startProviderAuthorization: vi.fn(),
}));

vi.mock("../../app/server/provider-start.server", () => ({
  startProviderAuthorization: mocks.startProviderAuthorization,
}));

vi.mock("../../app/server/config.server", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../app/server/config.server")>();
  return { ...actual, getWebsiteConfig: mocks.getWebsiteConfig };
});

vi.mock("../../app/server/auth-guard.server", () => ({
  requireLogin: mocks.requireLogin,
}));

vi.mock("../../app/services/python.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/python.server")>();
  return {
    ...actual,
    createPythonClient: mocks.createPythonClient,
  };
});

import { mapAttackAlerts } from "../../app/lib/discord";
import {
  action as alertsAction,
  loader as alertsLoader,
} from "../../app/pages/data/discord-alerts.server";
import AlertsRoute from "../../app/pages/discord-alerts";
import {
  createLoginCookieValue,
  createLoginSessionBinding,
  LOGIN_COOKIE_NAME,
} from "../../app/server/auth-cookies.server";
import * as alertsService from "../../app/services/discord-alerts.server";

const ORIGIN = "https://clashlens.example";
const IDENTITY = { provider: "discord", providerSubject: "110022003300440055" } as const;
const KEY = "3be934b5-68fa-4741-8c7b-e03592e4ad70";
const PLAYERS = [
  { tag: "#2PP", name: "Wanderer" },
  { tag: "#8QQ", name: "Nightfall" },
];
// The private API's payload: Wanderer's attack alerts on and summary off,
// Nightfall's the other way round.
const ALERTS = {
  players: [
    { ...PLAYERS[0], on: true, summary_on: false },
    { ...PLAYERS[1], on: false, summary_on: true },
  ],
  undelivered: null,
  dark_picture: false,
};

function post(fields: Record<string, string>): Request {
  return new Request(`${ORIGIN}/account/discord-alerts`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded", Origin: ORIGIN },
    body: new URLSearchParams({ idempotencyKey: KEY, ...fields }).toString(),
  });
}

async function renderPage(search = ""): Promise<string> {
  const path = "/account/discord-alerts";
  const handler = createStaticHandler([
    { path, Component: AlertsRoute, loader: alertsLoader as never },
  ]);
  const context = await handler.query(new Request(`${ORIGIN}${path}${search}`));
  if (context instanceof Response) throw new Error("unexpected route response");
  return renderToString(
    createElement(StaticRouterProvider, {
      router: createStaticRouter(handler.dataRoutes, context),
      context,
    }),
  )
    .replace(/<script[\s\S]*?<\/script>/g, "")
    .replace(/<!-- -->/g, "");
}

describe("Discord attack alerts settings", () => {
  let providers: string[];

  beforeEach(() => {
    mocks.getWebsiteConfig.mockReturnValue(loginConfig(ORIGIN));
    mocks.requireLogin.mockResolvedValue(IDENTITY);
    providers = ["discord"];
    mocks.createPythonClient.mockReturnValue({
      getAccount: async () => ({
        username: "wanderer",
        displayName: "Wanderer",
        preferences: {},
        providers,
      }),
      getAccountSummary: async () => ({
        username: "wanderer",
        displayName: "Wanderer",
        verifiedPlayers: PLAYERS,
        defaultPlayer: null,
      }),
    });
    mocks.requestJson.mockReset();
    mocks.requestJson.mockResolvedValue({ kind: "discord-attack-alerts", ...ALERTS });
  });

  const loadAlerts = (search = "") =>
    alertsLoader({
      request: new Request(`${ORIGIN}/account/discord-alerts${search}`),
    } as never);

  it("reads each player's two switches and the dark picture switch", async () => {
    const data = await loadAlerts();
    expect(data.alerts).toEqual({
      players: [
        { tag: "#2PP", name: "Wanderer", on: true, summaryOn: false },
        { tag: "#8QQ", name: "Nightfall", on: false, summaryOn: true },
      ],
      undelivered: null,
      darkPicture: false,
    });
    expect(data.saved).toBeNull();
  });

  it("keeps a player with no saved name nameless, for the page to name by tag", async () => {
    mocks.requestJson.mockResolvedValue({
      kind: "discord-attack-alerts",
      players: [{ tag: "#L82PYUC9J", name: null, on: false, summary_on: false }],
      undelivered: null,
      dark_picture: false,
    });
    expect((await loadAlerts()).alerts?.players).toEqual([
      { tag: "#L82PYUC9J", name: null, on: false, summaryOn: false },
    ]);
  });

  it.each([
    ["?alerts=on&tag=%238QQ", { outcome: "on", tag: "#8QQ", kind: "attack" }],
    ["?alerts=off&tag=%232PP", { outcome: "off", tag: "#2PP", kind: "attack" }],
    ["?summary=on&tag=%238QQ", { outcome: "on", tag: "#8QQ", kind: "summary" }],
    ["?alerts=failed&tag=%232PP", { outcome: "failed", tag: "#2PP", kind: "attack" }],
    ["?alerts=maybe&tag=%232PP", null],
  ])("reads what %s saved", async (search, saved) => {
    expect((await loadAlerts(search)).saved).toEqual(saved);
  });

  it("asks to connect Discord first when it isn't connected", async () => {
    providers = ["google"];
    const html = await renderPage();
    expect(html).toContain("Connect Discord first");
    expect(html).toContain('name="intent" value="connect-discord"');
    expect(html).not.toContain('role="switch"');
  });

  it("greys out Connect Discord while the handoff to Discord starts", async () => {
    providers = ["google"];
    const path = "/account/discord-alerts";
    const router = createMemoryRouter(
      [
        {
          path,
          Component: AlertsRoute,
          loader: alertsLoader as never,
          action: () => new Promise(() => {}),
        },
      ],
      { initialEntries: [path] },
    );
    await vi.waitFor(() => expect(router.state.initialized).toBe(true));
    const formData = new FormData();
    formData.set("intent", "connect-discord");
    formData.set("idempotencyKey", KEY);
    void router.navigate(path, { formMethod: "post", formData });
    await vi.waitFor(() => expect(router.state.navigation.state).toBe("submitting"));
    const html = renderToString(createElement(RouterProvider, { router })).replaceAll(
      "<!-- -->",
      "",
    );
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Opening Discord…<\/button>/);
    expect(html).not.toContain(">Connect Discord</button>");
  });

  it("says Discord connected after connecting it from this page", async () => {
    const html = await renderPage("?saved=discord-connected");
    expect(html).toMatch(/role="status"[^>]*>Discord connected\.</);
    expect(html.match(/role="switch"/g)).toHaveLength(5);
  });

  it("connects Discord through the existing flow and comes back here", async () => {
    const config = mocks.getWebsiteConfig();
    const login = createLoginCookieValue(IDENTITY, config.loginSecret, Date.now());
    mocks.startProviderAuthorization.mockResolvedValue(
      new Response(null, {
        status: 302,
        headers: { Location: "https://discord.example" },
      }),
    );
    const request = post({ intent: "connect-discord" });
    request.headers.set("cookie", `${LOGIN_COOKIE_NAME}=${login}`);
    const response = await alertsAction({ request } as never);
    expect(response.headers.get("Location")).toBe("https://discord.example");
    expect(mocks.startProviderAuthorization).toHaveBeenCalledWith(
      config,
      "discord",
      "link",
      "/account/discord-alerts",
      createLoginSessionBinding(login),
    );
  });

  it("says what to do about an alert Discord didn't deliver", async () => {
    mocks.requestJson.mockResolvedValue({
      kind: "discord-attack-alerts",
      ...ALERTS,
      undelivered: {
        tag: "#2PP",
        reason: "no_shared_server",
        at: "2026-10-12T06:00:00Z",
      },
    });
    const html = await renderPage();
    expect(html).toContain("A Discord message about Wanderer #2PP");
    expect(html).toContain("Reconnect Discord to add it");
    expect(html).toContain('name="intent" value="connect-discord"');
  });

  it("says so when the alert settings can't be read", async () => {
    mocks.requestJson.mockRejectedValue(new Error("down"));
    const html = await renderPage();
    expect(html).toContain("Your alerts could not be loaded.");
  });

  it.each([
    { failure: false, outcome: "on" },
    { failure: true, outcome: "failed" },
  ])("saves a switch and says it was $outcome", async ({ failure, outcome }) => {
    if (failure) mocks.requestJson.mockRejectedValue(new Error("refused"));
    const response = await alertsAction({
      request: post({ intent: "attack-alert", tag: "#8QQ", on: "on" }),
    } as never);
    expect(mocks.requestJson).toHaveBeenCalledWith("/v1/account/discord-alerts", {
      method: "POST",
      body: Buffer.from(JSON.stringify({ tag: "#8QQ", on: true, alert: "attack" })),
      requestId: KEY,
      identity: IDENTITY,
    });
    expect(response.headers.get("Location")).toBe(
      `/account/discord-alerts?alerts=${outcome}&tag=%238QQ`,
    );
  });

  it("saves a daily summary switch", async () => {
    const response = await alertsAction({
      request: post({ intent: "day-summary", tag: "#8QQ", on: "off" }),
    } as never);
    expect(mocks.requestJson).toHaveBeenCalledWith("/v1/account/discord-alerts", {
      method: "POST",
      body: Buffer.from(JSON.stringify({ tag: "#8QQ", on: false, alert: "day_summary" })),
      requestId: KEY,
      identity: IDENTITY,
    });
    expect(response.headers.get("Location")).toBe(
      "/account/discord-alerts?summary=off&tag=%238QQ",
    );
  });

  it("saves the account's dark picture switch without naming a player", async () => {
    const response = await alertsAction({
      request: post({ intent: "dark-picture", on: "on" }),
    } as never);
    expect(mocks.requestJson).toHaveBeenCalledWith("/v1/account/discord-alerts", {
      method: "POST",
      body: Buffer.from(JSON.stringify({ on: true, alert: "dark_picture" })),
      requestId: KEY,
      identity: IDENTITY,
    });
    expect(response.headers.get("Location")).toBe("/account/discord-alerts?dark=on");
  });

  it("shows the dark picture on, with the dark picture as the example", async () => {
    mocks.requestJson.mockResolvedValue({
      kind: "discord-attack-alerts",
      ...ALERTS,
      dark_picture: true,
    });
    const html = await renderPage("?dark=on");
    expect(html).toContain('role="status">Dark picture on.</p>');
    expect(html).toMatch(/<button[^>]*aria-checked="true"[^>]*aria-label="Dark picture"/);
    expect(html).toContain('src="/images/attack-alert-dark.webp"');
  });

  it("refuses a switch that is neither on nor off", async () => {
    const response = await alertsAction({
      request: post({ intent: "attack-alert", tag: "#8QQ", on: "yes" }),
    } as never);
    expect(response.status).toBe(400);
    expect(mocks.requestJson).not.toHaveBeenCalled();
  });

  it("rejects malformed alert settings from the private API", async () => {
    expect(mapAttackAlerts({ players: [{ tag: "#2PP", name: null, on: "yes" }] })).toBe(
      null,
    );
    expect(
      mapAttackAlerts({
        players: [{ tag: "#2PP", name: null, on: true }],
        undelivered: null,
        dark_picture: false,
      }),
    ).toBe(null);
    expect(mapAttackAlerts({ players: [], undelivered: null })).toBe(null);
    expect(
      mapAttackAlerts({
        players: [],
        undelivered: { tag: "#2PP", reason: "banned", at: "2026-10-12T06:00:00Z" },
        dark_picture: false,
      }),
    ).toBe(null);
    mocks.requestJson.mockResolvedValue({ kind: "discord-attack-alerts", players: 1 });
    await expect(alertsService.getAttackAlerts(IDENTITY)).rejects.toMatchObject({
      status: 502,
    });
  });
});
