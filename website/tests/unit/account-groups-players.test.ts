import { loginConfig } from "../fixtures/login-config";
import DOMAIN from "../../../testdata/w6-domain-contract.json";
import { CALENDAR } from "../fixtures/player-route-data";
import { createElement } from "react";
import { renderToString } from "react-dom/server";
import {
  createStaticHandler,
  createStaticRouter,
  StaticRouterProvider,
} from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  getWebsiteConfig: vi.fn(),
  requireLogin: vi.fn(),
  listGroups: vi.fn(),
  checkPlayerTag: vi.fn(),
  addGroupPlayer: vi.fn(),
  removeGroupPlayer: vi.fn(),
  getGroupComparison: vi.fn(),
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
    createPythonClient: () => ({ listGroups: mocks.listGroups }),
  };
});

vi.mock("../../app/services/group-comparison.server", () => ({
  getGroupComparison: mocks.getGroupComparison,
}));

vi.mock("../../app/services/group-players.server", () => ({
  checkPlayerTag: mocks.checkPlayerTag,
  addGroupPlayer: mocks.addGroupPlayer,
  removeGroupPlayer: mocks.removeGroupPlayer,
}));

import { mapGroups } from "../../app/lib/account-contracts";
import { action, loader } from "../../app/pages/data/watchlists.server";
import GroupsRoute from "../../app/pages/watchlists";
import { PythonApiError } from "../../app/services/python-response.server";
import { worstComparison, worstGroups } from "../fixtures/worst-case-accounts";

const ORIGIN = "https://clashlens.example";
const IDENTITY = { provider: "google", providerSubject: "11223344556677889900" } as const;
const IDEMPOTENCY_KEY = "3be934b5-68fa-4741-8c7b-e03592e4ad70";
const GROUP_ID = "6c1e3f8a-2a44-4b7d-9c0e-1f2a3b4c5d6e";
const TAG = "#P0LQ2Y8";

interface Outcome {
  status: number;
  data: {
    fieldErrors: { tag?: string };
    notice: string | null;
    playerIdempotencyKey: string;
    generalError: { error: { message: string } } | null;
  };
}

async function submit(fields: Record<string, string>): Promise<Outcome> {
  const result = (await action({
    request: new Request(`${ORIGIN}/account/watchlists`, {
      method: "POST",
      headers: {
        "content-type": "application/x-www-form-urlencoded",
        Origin: ORIGIN,
      },
      body: new URLSearchParams({
        groupId: GROUP_ID,
        idempotencyKey: IDEMPOTENCY_KEY,
        ...fields,
      }).toString(),
    }),
    context: undefined,
  } as never)) as { data: Outcome["data"]; init: { status?: number } };
  return { status: result.init.status ?? 200, data: result.data };
}

function groupWith(tags: string[]) {
  return {
    calendar: CALENDAR,
    limits: DOMAIN.groups,
    season: "1791176400",
    groups: [
      {
        groupId: GROUP_ID,
        name: "Clanmates",
        tags,
        players: tags.map((tag) => ({
          tag,
          name: null,
          trophies: null,
          state: "tracking",
        })),
      },
    ],
  };
}

describe("adding and removing one group player", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.getWebsiteConfig.mockReturnValue(loginConfig(ORIGIN));
    mocks.requireLogin.mockResolvedValue(IDENTITY);
    mocks.listGroups.mockResolvedValue(groupWith([]));
    mocks.checkPlayerTag.mockResolvedValue({ tag: TAG, state: "tracking" });
    mocks.addGroupPlayer.mockResolvedValue({
      tag: TAG,
      name: "Nova",
      trophies: 5412,
      state: "tracking",
    });
  });

  it("keeps trophies out of an add confirmation that may replay a saved response", async () => {
    const added = await submit({ action: "add-player", tag: " p0lq2y8 " });

    expect(added.status).toBe(200);
    expect(added.data.notice).toBe("Added Nova (#P0LQ2Y8).");
    expect(mocks.addGroupPlayer).toHaveBeenCalledWith(
      IDENTITY,
      GROUP_ID,
      TAG,
      IDEMPOTENCY_KEY,
    );
    expect(added.data.playerIdempotencyKey).not.toBe(IDEMPOTENCY_KEY);
  });

  it("adds a real player outside Legend League with a no-data label", async () => {
    mocks.checkPlayerTag.mockResolvedValue({ tag: TAG, state: "not_in_legend" });
    mocks.addGroupPlayer.mockResolvedValue({
      tag: TAG,
      name: "Nova",
      trophies: 3100,
      state: "not_in_legend",
    });

    const added = await submit({ action: "add-player", tag: TAG });

    expect(added.data.notice).toBe(
      "Added Nova (#P0LQ2Y8). Not in Legend League, no data.",
    );
  });

  it.each([
    [
      "a malformed tag",
      { tag: "hello!" },
      [],
      400,
      "Enter one valid player tag, like #2PY0LQ.",
    ],
    ["a duplicate", { tag: TAG }, [TAG], 409, "#P0LQ2Y8 is already in this watchlist."],
    [
      "a 21st player",
      { tag: TAG },
      Array.from({ length: 20 }, (_, index) => `#2${"PYLQGRJCUV"[index % 10]}${index}`),
      422,
      "This watchlist already has 20 players, the most a comparison shows.",
    ],
  ])(
    "refuses %s before checking the tag with the game",
    async (_, fields, tags, status, message) => {
      mocks.listGroups.mockResolvedValue(groupWith(tags));

      const refused = await submit({ action: "add-player", ...fields });

      expect(refused.status).toBe(status);
      expect(refused.data.fieldErrors.tag).toContain(message);
      expect(mocks.checkPlayerTag).not.toHaveBeenCalled();
      expect(mocks.addGroupPlayer).not.toHaveBeenCalled();
    },
  );

  it.each([
    ["not_found", 422, "Clash of Clans has no player with the tag #P0LQ2Y8."],
    ["checking", 409, "Still checking #P0LQ2Y8 with Clash of Clans."],
    ["failed", 503, "Clash of Clans could not be reached to check #P0LQ2Y8."],
  ])("does not add a tag the game answered %s for", async (state, status, message) => {
    mocks.checkPlayerTag.mockResolvedValue({ tag: TAG, state });

    const refused = await submit({ action: "add-player", tag: TAG });

    expect(refused.status).toBe(status);
    expect(refused.data.fieldErrors.tag).toContain(message);
    expect(mocks.addGroupPlayer).not.toHaveBeenCalled();
  });

  it("shows Python's refusal when the group filled up meanwhile", async () => {
    mocks.addGroupPlayer.mockRejectedValue(
      new PythonApiError(422, { error: "group_full" }),
    );

    const refused = await submit({ action: "add-player", tag: TAG });

    expect(refused.status).toBe(422);
    expect(refused.data.fieldErrors.tag).toContain("already has 20 players");
  });

  it("explains a lookup refused by the per-connection limit", async () => {
    mocks.checkPlayerTag.mockRejectedValue(
      new PythonApiError(429, { error: "rate_limited", retry_after_seconds: 60 }),
    );

    const refused = await submit({ action: "add-player", tag: TAG });

    expect(refused.status).toBe(429);
    expect(refused.data.fieldErrors.tag).toBe(
      "Too many player checks from your connection. Wait a minute and try again.",
    );
  });

  it("removes one player without a page redirect", async () => {
    const removed = await submit({ action: "remove-player", tag: TAG });

    expect(removed.status).toBe(200);
    expect(removed.data.notice).toBe("Removed #P0LQ2Y8 from the watchlist.");
    expect(mocks.removeGroupPlayer).toHaveBeenCalledWith(
      IDENTITY,
      GROUP_ID,
      TAG,
      IDEMPOTENCY_KEY,
    );
    expect(mocks.checkPlayerTag).not.toHaveBeenCalled();
  });

  it("reports a group deleted elsewhere", async () => {
    mocks.removeGroupPlayer.mockRejectedValue(
      new PythonApiError(404, { error: "group_not_found" }),
    );

    const removed = await submit({ action: "remove-player", tag: TAG });

    expect(removed.data.generalError?.error.message).toBe(
      "The watchlist no longer exists. Refresh the page.",
    );
  });

  it("lists a full, a one-player and an empty group with worst-case names", async () => {
    const html = await renderGroups(worstGroups());
    for (const text of ["20 of 20 players", "1 of 20 players", "No players yet"])
      expect(html).toContain(text);
  });
});

/** The page as server-rendered HTML, after a no-JavaScript form result if given. */
async function renderGroups(
  groups: ReturnType<typeof worstGroups>,
  actionData?: object,
  search = "",
  previews: object = {},
  previewDays: string | null = null,
) {
  const keys = Object.fromEntries(
    groups.map((group) => [group.groupId, IDEMPOTENCY_KEY]),
  );
  const handler = createStaticHandler([
    {
      path: "/account/watchlists",
      Component: GroupsRoute,
      action: () => actionData,
      loader: () => ({
        calendar: CALENDAR,
        limits: DOMAIN.groups,
        groups,
        previews,
        previewDays,
        season: null,
        error: null,
        createIdempotencyKey: IDEMPOTENCY_KEY,
        updateIdempotencyKeys: keys,
        deleteIdempotencyKeys: keys,
        addIdempotencyKeys: keys,
        removeIdempotencyKeys: {},
      }),
    },
  ]);
  const context = await handler.query(
    actionData === undefined
      ? new Request(`${ORIGIN}/account/watchlists${search}`)
      : new Request(`${ORIGIN}/account/watchlists`, {
          method: "POST",
          body: new FormData(),
        }),
  );
  if (context instanceof Response) throw new Error("unexpected response");
  return renderToString(
    createElement(StaticRouterProvider, {
      router: createStaticRouter(handler.dataRoutes, context),
      context,
    }),
  ).replaceAll("<!-- -->", "");
}

describe("watchlist data", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.getWebsiteConfig.mockReturnValue(loginConfig(ORIGIN));
    mocks.requireLogin.mockResolvedValue(IDENTITY);
    mocks.checkPlayerTag.mockResolvedValue({ tag: TAG, state: "tracking" });
  });

  it("explains a pending Season reset in both the add notice and the saved member", async () => {
    mocks.listGroups.mockResolvedValue(groupWith([]));
    mocks.addGroupPlayer.mockResolvedValue({
      tag: TAG,
      name: "Nova",
      trophies: null,
      state: "tracking",
      seasonResetPending: true,
    });
    const added = await submit({ action: "add-player", tag: TAG });
    expect(added.data.notice).toBe(
      "Added Nova (#P0LQ2Y8). Waiting for this player's Season reset.",
    );
    const listed = mapGroups({
      calendar: CALENDAR,
      limits: DOMAIN.groups,
      season: "1791176400",
      groups: [
        {
          group_id: GROUP_ID,
          name: "Clanmates",
          tags: [TAG],
          players: [
            {
              tag: TAG,
              name: "Nova",
              trophies: null,
              state: "tracking",
              season_reset_pending: true,
            },
          ],
        },
      ],
    });
    expect(listed?.groups[0]?.players[0]).toMatchObject({
      trophies: null,
      seasonResetPending: true,
    });
  });

  it("reads each list's today and last 7 days, with the Clasher's own players marked", async () => {
    const groups = worstGroups();
    const [full] = groups;
    const comparison = worstComparison(7);
    comparison.players = [
      { ...comparison.players[0]!, tag: full!.players[0]!.tag, name: "Theo", you: false },
      {
        ...comparison.players[1]!,
        tag: "#2QQ",
        name: "Ember",
        you: true,
        inGroup: false,
        status: "tracking",
        trophies: 6364,
        seasonResetPending: false,
        today: { net: -42, gained: 40, lost: 82, attacks: 1, defenses: 2 },
      },
    ];
    comparison.players[0]!.today = {
      net: 65,
      gained: 105,
      lost: 40,
      attacks: 3,
      defenses: 1,
    };
    mocks.listGroups.mockResolvedValue({
      calendar: CALENDAR,
      limits: DOMAIN.groups,
      season: "1791176400",
      groups,
    });
    mocks.getGroupComparison.mockImplementation(async (_, groupId: string) => {
      if (groupId === full!.groupId) return comparison;
      throw new PythonApiError(503, { error: "unavailable" });
    });
    const loaded = await loader({
      request: new Request(`${ORIGIN}/account/watchlists`),
    } as never);
    // An empty list is not read; one that fails only loses its preview.
    expect(mocks.getGroupComparison).toHaveBeenCalledTimes(2);
    expect(mocks.getGroupComparison).toHaveBeenCalledWith(IDENTITY, full!.groupId, 7);
    expect(Object.keys(loaded.previews ?? {})).toEqual([full!.groupId]);
    expect(loaded.previewDays).toBe("30 Jul – 5 Aug");
    const preview = loaded.previews![full!.groupId]!;
    expect(preview.map(({ name, you, today }) => ({ name, you, today }))).toEqual([
      { name: "Theo", you: false, today: 65 },
      { name: "Ember", you: true, today: -42 },
    ]);
    expect(preview.every(({ days }) => days.length === 7)).toBe(true);
  });
});
