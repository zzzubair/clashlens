vi.mock("../../app/services/players.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/players.server")>();
  return {
    ...actual,
    getPlayer: async (...args: Parameters<typeof actual.getPlayer>) =>
      mocks.createPythonClient().getPlayer(...args),
  };
});
vi.mock("../../app/services/public-user.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/public-user.server")>();
  return {
    ...actual,
    getPublicUser: async (...args: Parameters<typeof actual.getPublicUser>) =>
      mocks.createPythonClient().getPublicUser(...args),
  };
});
import { PassThrough } from "node:stream";
import { createElement } from "react";
import { renderToPipeableStream } from "react-dom/server";
import {
  createStaticHandler,
  createStaticRouter,
  StaticRouterProvider,
} from "react-router";
import { beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  requireLogin: vi.fn(),
  readLoginIdentity: vi.fn(),
  createPythonClient: vi.fn(),
  getAttackAlerts: vi.fn(),
  getOverlay: vi.fn(),
  getPublicUserDays: vi.fn(),
}));

vi.mock("../../app/server/config.server", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../app/server/config.server")>();
  return {
    ...actual,
    getWebsiteConfig: () =>
      actual.loadWebsiteConfig({
        NODE_ENV: "test",
        CLASHLENS_PUBLIC_ORIGIN: "https://clashlens.example",
      }),
  };
});

vi.mock("../../app/server/auth-guard.server", () => ({
  requireLogin: mocks.requireLogin,
}));

vi.mock("../../app/server/actions.server", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../app/server/actions.server")>();
  return { ...actual, readLoginIdentity: mocks.readLoginIdentity };
});

vi.mock("../../app/services/python.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/python.server")>();
  return { ...actual, createPythonClient: mocks.createPythonClient };
});

vi.mock("../../app/services/discord-alerts.server", () => ({
  getAttackAlerts: mocks.getAttackAlerts,
}));

vi.mock("../../app/services/obs-overlay.server", () => ({
  getOverlay: mocks.getOverlay,
}));

vi.mock("../../app/services/public-user-days.server", () => ({
  getPublicUserDays: mocks.getPublicUserDays,
}));

import { loader } from "../../app/pages/data/profile.server";
import UserRoute from "../../app/pages/profile";
import { PythonApiError } from "../../app/services/python-response.server";
import { CALENDAR } from "../fixtures/player-route-data";

const data = {
  user: {
    username: "nova88",
    displayName: "Nova",
    verifiedPlayers: [
      {
        tag: "#2PP",
        name: "Nova",
        clan: "Night Owls",
        state: "tracking",
        reason: null,
        trophies: 5300,
        seasonResetPending: false,
        rank: 1234,
        league: null,
        today: { net: 28, attacks: 5, defenses: 3 },
      },
      {
        tag: "#8PY",
        name: "Second",
        clan: null,
        state: "tracking",
        reason: null,
        trophies: 5100,
        seasonResetPending: false,
        rank: null,
        league: null,
        today: { net: null, attacks: 2, defenses: 0 },
      },
      {
        tag: "#2PQ",
        name: "Quiet",
        clan: null,
        state: "tracking",
        reason: "no_legend_battles",
        trophies: null,
        seasonResetPending: false,
        rank: null,
        league: null,
        today: null,
      },
      {
        tag: "#9PY",
        name: "Demoted",
        clan: null,
        state: "not_in_legend",
        reason: null,
        trophies: 4900,
        seasonResetPending: false,
        rank: null,
        league: "Electro League 33",
        today: { net: -40, attacks: 0, defenses: 1 },
      },
    ],
  },
  notFound: false,
  error: null,
  owner: null,
};

const IDENTITY = { provider: "google", providerSubject: "11223344556677889900" };

const client = {
  getPublicUser: vi.fn(),
  getAccount: vi.fn(),
  getPlayer: vi.fn(),
};

const alertsFor = (...switches: Array<[boolean, boolean]>) => ({
  players: switches.map(([on, summaryOn], index) => ({
    tag: `#${index}PP`,
    name: null,
    on,
    summaryOn,
  })),
  undelivered: null,
});

beforeEach(() => {
  vi.clearAllMocks();
  mocks.requireLogin.mockResolvedValue(IDENTITY);
  mocks.readLoginIdentity.mockResolvedValue(IDENTITY);
  client.getPublicUser.mockResolvedValue(data.user);
  client.getAccount.mockResolvedValue({
    username: "nova88",
    displayName: "Nova",
    preferences: {},
    providers: ["google", "discord"],
  });
  mocks.getAttackAlerts.mockResolvedValue(alertsFor([true, false], [false, false]));
  mocks.getOverlay.mockResolvedValue({
    tag: "#2PP",
    players: [{ tag: "#2PP", name: "Nova", league: null }],
  });
  mocks.createPythonClient.mockReturnValue(client);
  mocks.getPublicUserDays.mockRejectedValue(new PythonApiError(503, { error: "x" }));
});

/** The profile page; `signedInAs` is who the top bar says is signed in. */
async function renderProfile(
  search: string,
  loaderData: object = data,
  signedInAs: string | null = null,
) {
  const handler = createStaticHandler([
    {
      id: "root",
      path: "/",
      loader: () => ({ accountUsername: signedInAs }),
      children: [
        { path: "users/:username", Component: UserRoute, loader: () => loaderData },
      ],
    },
  ]);
  const context = await handler.query(
    new Request(`https://clashlens.example/users/nova88${search}`),
  );
  if (context instanceof Response) throw new Error("unexpected response");
  // The page once everything streaming in has arrived.
  const html = await new Promise<string>((resolve, reject) => {
    const sink = new PassThrough();
    let text = "";
    sink.on("data", (chunk) => (text += chunk));
    sink.on("end", () => resolve(text));
    const { pipe } = renderToPipeableStream(
      createElement(StaticRouterProvider, {
        router: createStaticRouter(handler.dataRoutes, context),
        context,
        hydrate: false,
      }),
      { onAllReady: () => pipe(sink), onShellError: reject },
    );
  });
  // A part that streamed in after the page follows it hidden, with a script
  // that swaps it in for its stand-in: read it in that place.
  const streamed = html.indexOf('<div hidden id="S:0">');
  const page =
    streamed === -1
      ? html
      : html.slice(0, html.indexOf("<!--$?-->")) + html.slice(streamed);
  return page
    .replace(/<!--\/?\$-->/g, "")
    .replaceAll("<!-- -->", "")
    .replaceAll(' data-discover="true"', "");
}

it("says a linked tag is unknown to the game without asking for a new search", async () => {
  const lost = {
    ...data.user.verifiedPlayers[0],
    state: "not_found",
    today: null,
  };
  const html = await renderProfile("", {
    ...data,
    user: { ...data.user, verifiedPlayers: [lost] },
  });
  expect(html).toContain("Player not found. Clash of Clans has no player with this tag.");
  expect(html).not.toContain("search again");
});

async function loadProfile() {
  const result = (await loader({
    params: { username: "nova88" },
    request: new Request("https://clashlens.example/users/nova88"),
  } as never)) as unknown as { data: { owner: unknown; user: unknown } };
  return result.data;
}

it("shows up to 500 linked players' cards at once, with one read for all their days", async () => {
  // 500 is the most a public profile shows.
  const tags = Array.from(
    { length: 500 },
    (_, index) =>
      `#2${[...index.toString(12).padStart(3, "0")].map((digit) => "089PYLQGRJCU"[parseInt(digit, 12)]).join("")}`,
  );
  expect(new Set(tags).size).toBe(500);
  client.getPublicUser.mockResolvedValue({
    ...data.user,
    verifiedPlayers: tags.map((tag) => ({
      ...data.user.verifiedPlayers[0],
      tag,
    })),
  });
  // The read never answers: the cards don't wait for it.
  mocks.getPublicUserDays.mockReturnValue(new Promise(() => {}));
  const loaded = (await loadProfile()) as {
    user: { verifiedPlayers: unknown[] };
    days?: Promise<unknown>;
  };
  expect(loaded.user.verifiedPlayers).toHaveLength(500);
  expect(loaded.days).toBeInstanceOf(Promise);
  await vi.waitFor(() => expect(mocks.getPublicUserDays).toHaveBeenCalledTimes(1));
  expect(client.getPlayer).not.toHaveBeenCalled();
});

it("reads the owner's tool statuses only for the profile's signed-in owner", async () => {
  const own = await loadProfile();
  expect(own.user).toEqual(data.user);
  expect(own.owner).toEqual({ alerts: "On for 1 of 2 players", overlay: "Showing Nova" });
  expect(mocks.createPythonClient).toHaveBeenCalledWith(IDENTITY);
  mocks.getAttackAlerts.mockResolvedValue(alertsFor([true, true]));
  mocks.getOverlay.mockResolvedValue({ tag: null, players: [] });
  expect((await loadProfile()).owner).toEqual({ alerts: "On", overlay: "Not set up" });
  // Only attack alerts count; a daily summary alone is not an attack alert.
  mocks.getAttackAlerts.mockResolvedValue(alertsFor([false, true]));
  mocks.getOverlay.mockRejectedValue(new PythonApiError(503, { error: "x" }));
  expect((await loadProfile()).owner).toEqual({ alerts: "Off", overlay: null });

  // Saved switches send nothing once Discord is disconnected.
  mocks.getAttackAlerts.mockClear();
  mocks.getAttackAlerts.mockResolvedValue(alertsFor([true, true]));
  client.getAccount.mockResolvedValue({
    username: "nova88",
    displayName: "Nova",
    preferences: {},
    providers: ["google"],
  });
  expect((await loadProfile()).owner).toEqual({
    alerts: "Discord not connected",
    overlay: null,
  });
  expect(mocks.getAttackAlerts).not.toHaveBeenCalled();

  client.getAccount.mockResolvedValue({
    username: "other",
    displayName: "Other",
    preferences: {},
    providers: ["google", "discord"],
  });
  expect((await loadProfile()).owner).toBeNull();

  mocks.readLoginIdentity.mockResolvedValue(null);
  expect((await loadProfile()).owner).toBeNull();

  // A failed owner read still shows the public profile, without the statuses.
  mocks.readLoginIdentity.mockResolvedValue(IDENTITY);
  client.getAccount.mockRejectedValue(new PythonApiError(503, { error: "x" }));
  const failed = await loadProfile();
  expect(failed.user).toEqual(data.user);
  expect(failed.owner).toBeNull();
});

it("shows other visitors no Edit button and no tools", async () => {
  const html = await renderProfile("", data, "someone");
  for (const text of [">Edit<", "Your tools", "profile-tool"])
    expect(html).not.toContain(text);
});

const savedDay = (day: number, trophyChange: number | null, attacks = 8) => ({
  day,
  attacks,
  defenses: 8,
  trophyChange,
  unplayed: false,
  listed: true,
});

it("reads each linked player's Season heat map and Reset rank in one read", async () => {
  const hour = 3_600_000;
  const seasonStart = Date.now() - 53 * hour;
  mocks.getPublicUserDays.mockResolvedValue({
    calendar: {
      ...CALENDAR,
      season_start: new Date(seasonStart).toISOString(),
      day_number: 3,
    },
    seasonStart: new Date(seasonStart).toISOString(),
    players: [
      {
        tag: "#2PP",
        resetRank: 1300,
        seasonWeeks: [],
        heatmapDayNumbers: [1, 2, 3],
        days: [savedDay(1, -20), savedDay(2, 40), savedDay(3, null, 2)],
      },
    ],
  });
  const loaded = (await loadProfile()) as {
    days?: Promise<
      Record<
        string,
        {
          resetRank: number | null;
          season: {
            start: number;
            today: number;
            days: { day: number; net: number | null }[];
          } | null;
        }
      >
    >;
  };
  const days = (await loaded.days)!;
  expect(Object.keys(days)).toEqual(["#2PP"]);
  expect(mocks.getPublicUserDays).toHaveBeenCalledTimes(1);
  expect(mocks.getPublicUserDays).toHaveBeenCalledWith("nova88");
  expect(client.getPlayer).not.toHaveBeenCalled();
  expect(days["#2PP"]!.resetRank).toBe(1300);
  expect(days["#2PP"]!.season).toMatchObject({ start: seasonStart, today: 3 });
  expect(days["#2PP"]!.season!.days.map(({ day, net }) => [day, net])).toEqual([
    [1, -20],
    [2, 40],
    [3, null],
  ]);

  mocks.getPublicUserDays.mockRejectedValue(new PythonApiError(503, { error: "x" }));
  const failed = (await loadProfile()) as { days?: Promise<Record<string, unknown>> };
  expect(await failed.days).toEqual({});
});

it("reads no Reset rank or heat map on a Season's Day 1, before its first Reset", async () => {
  const start = Date.now() - 5 * 3_600_000;
  mocks.getPublicUserDays.mockResolvedValue({
    calendar: { ...CALENDAR, season_start: new Date(start).toISOString(), day_number: 1 },
    seasonStart: new Date(start).toISOString(),
    players: [
      {
        tag: "#2PP",
        resetRank: null,
        seasonWeeks: [],
        heatmapDayNumbers: [],
        days: [savedDay(1, null, 0)],
      },
    ],
  });
  const loaded = (await loadProfile()) as {
    days?: Promise<Record<string, { resetRank: number | null; season: unknown }>>;
  };
  expect((await loaded.days)!["#2PP"]).toEqual({ resetRank: null, season: null });
});
