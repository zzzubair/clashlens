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
import { mapGroups } from "../../app/lib/account-contracts";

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

import GroupsRoute, { action, loader } from "../../app/routes/account.groups";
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

  it("explains a pending Season reset in both the add notice and member row", async () => {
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
    const handler = createStaticHandler([
      {
        path: "/account/watchlists",
        Component: GroupsRoute,
        loader: () => ({
          calendar: CALENDAR,
          limits: DOMAIN.groups,
          groups: listed?.groups ?? [],
          previews: {},
          // No Season: this checks the server's waiting flag, not the clock.
          season: null,
          error: null,
          createIdempotencyKey: IDEMPOTENCY_KEY,
          updateIdempotencyKeys: { [GROUP_ID]: IDEMPOTENCY_KEY },
          deleteIdempotencyKeys: { [GROUP_ID]: IDEMPOTENCY_KEY },
          addIdempotencyKeys: { [GROUP_ID]: IDEMPOTENCY_KEY },
          removeIdempotencyKeys: { [GROUP_ID]: { [TAG]: IDEMPOTENCY_KEY } },
        }),
      },
    ]);
    const context = await handler.query(new Request(`${ORIGIN}/account/watchlists`));
    if (context instanceof Response) throw new Error("unexpected response");
    const html = renderToString(
      createElement(StaticRouterProvider, {
        router: createStaticRouter(handler.dataRoutes, context),
        context,
      }),
    ).replaceAll("&#x27;", "'");
    expect(html).toContain("Waiting for this player's Season reset");
    expect(html).not.toContain("6,000");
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

  it("loads overlapping Watchlists once and shows linked players only once per list", async () => {
    const other = "2f721944-b910-4d0c-8bb2-2d0f89b47c30";
    const player = (tag: string) => ({
      tag,
      name: null,
      state: "tracking",
      trophies: 5200,
    });
    const group = (group_id: string, name: string, tags: string[]) => ({
      group_id,
      name,
      tags,
      players: tags.map(player),
    });
    const listing = mapGroups({
      calendar: CALENDAR,
      limits: DOMAIN.groups,
      season: "1783918800",
      groups: [
        group(GROUP_ID, "Rivals", ["#2PP", "#8PY"]),
        group(other, "Friends", ["#2PP", "#9PY"]),
      ],
      previews: {
        day_starts: worstComparison(7).dayStarts,
        players: ["#2PP", "#8PY", "#9PY"].map((tag) => ({
          ...player(tag),
          you: tag === "#9PY",
          days: [null, null, null, null, null, 10, 40],
          net: 40,
          today: -16,
        })),
      },
    });
    mocks.listGroups.mockResolvedValue(listing);
    const loaded = await loader({
      request: new Request(`${ORIGIN}/account/watchlists`),
    } as never);
    expect(mocks.listGroups).toHaveBeenCalledExactlyOnceWith(true);
    expect(mocks.getGroupComparison).not.toHaveBeenCalled();
    expect(loaded.previews?.[GROUP_ID]?.map((p) => p.tag)).toEqual([
      "#2PP",
      "#8PY",
      "#9PY",
    ]);
    expect(loaded.previews?.[other]?.map((p) => p.tag)).toEqual(["#2PP", "#9PY"]);
    expect(loaded.previews?.[other]?.[1]).toMatchObject({
      you: true,
      today: -16,
      net: 40,
    });
    expect(loaded.previewDays).toBe("30 Jul – 5 Aug");
  });

  it("shows each list's today and last 7 days, with the Clasher's own players marked", async () => {
    const groups = worstGroups();
    const [full, single] = groups;
    // The full list's comparison reads; the one-player list's fails and loses
    // only its bars; the empty list is not read at all.
    const comparison = worstComparison(7);
    comparison.players = [
      { ...comparison.players[0]!, tag: full!.players[0]!.tag, name: "Theo" },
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
    expect(mocks.getGroupComparison).toHaveBeenCalledTimes(2);
    expect(mocks.getGroupComparison).toHaveBeenCalledWith(IDENTITY, full!.groupId, 7);
    expect(Object.keys(loaded.previews ?? {})).toEqual([full!.groupId]);
    expect(loaded.previewDays).toBe("30 Jul – 5 Aug");

    const html = (
      await renderGroups(groups, undefined, "", loaded.previews, loaded.previewDays)
    ).replaceAll("−", "-");
    const fullCard = html.slice(html.indexOf(`<li id="group-${full!.groupId}"`));
    const singleCard = html.slice(html.indexOf(`<li id="group-${single!.groupId}"`));
    // Who the list holds, then the Clasher's own players shown beside it.
    expect(fullCard).toContain("20 watched + 1 yours");
    expect(fullCard).toMatch(
      /Theo<\/a>[^]*?Today <\/span><span class="score-positive">\+65</,
    );
    expect(fullCard).toMatch(
      /<li class="group-member-you">[^]*?Ember<\/a><span class="you-badge" aria-hidden="true">You<\/span>[^]*?#2QQ, you, not in this watchlist[^]*?-42/,
    );
    expect(fullCard.match(/class="group-day-bars"/g)).toHaveLength(2);
    // The bars are named "Last 7 days" as Rankings names its own, their
    // dates on hover and behind the ⓘ with how they are scaled.
    expect(fullCard).toMatch(
      /<span class="last-days">Last 7 days<details class="last-days-info"><summary title="30 Jul – 5 Aug">[^]*?30 Jul – 5 Aug, one bar a day\. Each player&#x27;s bars have their own scale/,
    );
    // Each row on its own scale: its biggest day reaches the band's edge.
    const rows = fullCard.match(
      /<span class="group-day-bars"[^]*?<\/span><\/span>(?=<span class="sr-only"|<span class="group-member)/g,
    );
    expect(rows).toHaveLength(2);
    for (const row of rows!) expect(row).toContain("--size:50%");
    // A list without its comparison still shows names and trophies, without bars.
    expect(singleCard.slice(0, singleCard.indexOf("</li></ol>"))).not.toContain(
      "group-day-bars",
    );
    expect(singleCard).toContain("1 watched");
    expect(singleCard).not.toContain("yours");
  });

  it("lists a full, a one-player and an empty group with worst-case names", async () => {
    const html = await renderGroups(worstGroups());
    for (const text of ["20 of 20 players", "1 of 20 players", "No players yet"])
      expect(html).toContain(text);
  });

  it("opens adding and editing below the card's buttons without needing JavaScript", async () => {
    const html = await renderGroups(worstGroups());
    const card = html.slice(html.indexOf(`<li id="group-${GROUP_ID}"`));
    // Add player and Edit are plain links to their panel; each panel holds
    // ordinary forms and starts closed.
    for (const panel of ["add", "edit"]) {
      expect(card).toContain(
        `href="/account/watchlists?group=${GROUP_ID}&amp;panel=${panel}#group-${GROUP_ID}"`,
      );
      expect(card).toContain(
        `<div id="group-${GROUP_ID}-${panel}" class="group-panel" hidden="">`,
      );
    }
    expect(card).toMatch(
      /action="\/account\/watchlists" method="post"><input type="hidden" name="action" value="add-player"\/>/,
    );
    // Edit renames the watchlist without JavaScript.
    expect(card).toMatch(
      /<div id="[^"]+-edit" class="group-panel" hidden="">[^]*?name="action" value="update"[^]*?>Save name<\/button>/,
    );
    // Deleting takes a second, explicit step.
    expect(card).toMatch(
      /<summary[^>]*>Delete watchlist<\/summary>[^]*?>Yes, delete watchlist<\/button>/,
    );
    expect(html).not.toMatch(/class="group-panel">/);
  });

  it("opens the panel a no-JavaScript link asks for, in that card only", async () => {
    const card = (html: string) =>
      html.slice(html.indexOf(`<li id="group-${GROUP_ID}"`)).split('<li id="group-')[1];
    const add = await renderGroups(
      worstGroups(),
      undefined,
      `?group=${GROUP_ID}&panel=add`,
    );
    expect(card(add)).toContain(`<div id="group-${GROUP_ID}-add" class="group-panel">`);
    expect(card(add)).toContain(
      `href="/account/watchlists#group-${GROUP_ID}" aria-expanded="true" aria-controls="group-${GROUP_ID}-add"><svg`,
    );
    expect(card(add)).toContain("</svg>Add player</a>");
    expect(add.match(/class="group-panel">/g)).toHaveLength(1);

    const edit = await renderGroups(
      worstGroups(),
      undefined,
      `?group=${GROUP_ID}&panel=edit`,
    );
    expect(card(edit)).toContain(`<div id="group-${GROUP_ID}-edit" class="group-panel">`);
    // Edit lists the players with their Remove buttons, so the plain list steps aside.
    expect(card(edit)).not.toContain("group-members");
    expect(edit.match(/class="group-panel">/g)).toHaveLength(1);
  });

  it("reopens the panel a no-JavaScript form came from, with its result", async () => {
    const reply = (action: string, outcome: object) => ({
      action,
      groupId: GROUP_ID,
      createIdempotencyKey: IDEMPOTENCY_KEY,
      updateIdempotencyKey: IDEMPOTENCY_KEY,
      deleteIdempotencyKey: IDEMPOTENCY_KEY,
      playerIdempotencyKey: IDEMPOTENCY_KEY,
      fieldErrors: {},
      notice: null,
      generalError: null,
      values: { name: "Taken", tag: "#2PP", action, groupId: GROUP_ID },
      ...outcome,
    });
    const card = (html: string) =>
      html.slice(html.indexOf(`<li id="group-${GROUP_ID}"`)).split('<li id="group-')[1];

    const added = card(
      await renderGroups(
        worstGroups(),
        reply("add-player", { fieldErrors: { tag: "Not a player." } }),
      ),
    );
    expect(added).toContain(`<div id="group-${GROUP_ID}-add" class="group-panel">`);
    expect(added).toContain("Not a player.");
    expect(added).toContain('value="#2PP"');
    expect(added).toContain(
      `<div id="group-${GROUP_ID}-edit" class="group-panel" hidden="">`,
    );

    const renamed = await renderGroups(
      worstGroups(),
      reply("update", {
        fieldErrors: { name: "A group with this name already exists." },
      }),
    );
    expect(card(renamed)).toContain(
      `<div id="group-${GROUP_ID}-edit" class="group-panel">`,
    );
    expect(card(renamed)).toContain("A group with this name already exists.");
    expect(card(renamed)).toContain('value="Taken"');
    expect(renamed.match(/class="group-panel">/g)).toHaveLength(1);

    const deleted = card(
      await renderGroups(
        worstGroups(),
        reply("delete", {
          generalError: { error: { code: "conflict", message: "Gone elsewhere." } },
        }),
      ),
    );
    expect(deleted).toContain(`<div id="group-${GROUP_ID}-edit" class="group-panel">`);
    expect(deleted).toMatch(/<details class="group-delete-step" open="">/);
    expect(deleted).toContain("Gone elsewhere.");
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
