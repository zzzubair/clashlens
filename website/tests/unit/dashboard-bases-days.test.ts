import { renderRouteMarkup } from "../fixtures/static-route";
import {
  requestJson,
  readLoginIdentity,
  signedInResource,
} from "../fixtures/dashboard-resource";
import { PythonApiError } from "../../app/services/python-response.server";
import { RAW_DAY_FACTS } from "../fixtures/player-route-data";
import { createElement } from "react";

import { createStaticHandler } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { OpponentsCard, type BasesDay } from "../../app/components/OpponentsCard";
import { loader } from "../../app/routes/player-bases";
import { getPlayerBases } from "../../app/services/dashboard.server";

const ORIGIN = "https://clashlens.example";
const TAG = "#2PP";

/** What GET /v1/players/{tag}/bases?day=3 returned for the saved battles in
 * python/tests/test_dashboard_bases_postgres.py, the typical base only. */
const DAY_3 = {
  tag: TAG,
  season_day_number: 3,
  ...RAW_DAY_FACTS,
  ranked_day_start: "2026-08-03T05:00:00+00:00",
  opponents: [
    {
      tag: "#8PP",
      name: "Typical",
      reset_trophies: 5400,
      hit: {
        stars: 3,
        destruction_percentage: 100,
        trophy_change: 40,
        battle_timestamp: "2026-08-03T12:30:00Z",
      },
      defenses: [
        { stars: 2, trophy_change: -16, yours: false },
        { stars: 3, trophy_change: -40, yours: true },
      ],
      observed_at: "2026-08-03T14:00:00+00:00",
      legends_held: { held: 58, defenses: 208, lost: 6400 },
    },
  ],
};

async function render(element: ReturnType<typeof createElement>) {
  const handler = createStaticHandler([{ path: "/", Component: () => element }]);
  const context = await handler.query(new Request(`${ORIGIN}/`));
  return renderRouteMarkup(handler, context);
}

describe("Bases you attacked on earlier Legend days", () => {
  it("reads an earlier day's bases with that day's comparisons", async () => {
    requestJson.mockResolvedValueOnce(DAY_3);
    const read = await getPlayerBases(TAG, 3);
    expect(requestJson).toHaveBeenCalledWith("/v1/players/%232PP/bases?day=3", {
      method: "GET",
      timeoutMs: 15_000,
    });
    expect(read.dayNumber).toBe(3);
    expect(read.rows?.[0]).toMatchObject({
      name: "Typical",
      resetTrophies: 5400,
      defenses: [{ trophyChange: -16 }, { trophyChange: -40, yours: true }],
      legends: { held: 58, defenses: 208, lost: 6400 },
    });

    // A day without the player's battles saved, and a reply for another day.
    requestJson.mockResolvedValueOnce({ ...DAY_3, opponents: null });
    expect(await getPlayerBases(TAG, 3)).toEqual({ dayNumber: 3, rows: null });
    requestJson.mockResolvedValueOnce(DAY_3);
    await expect(getPlayerBases(TAG, 4)).rejects.toMatchObject({ status: 502 });
  });

  it("shows the day button on today, with no later day to step to", async () => {
    const card = (dayNumber: number | null) =>
      render(
        createElement(OpponentsCard, {
          dayNumber,
          days: { chosen: null, read: new Map(), choose: () => {} },
          rows: [],
          timeZone: "UTC",
        }),
      );
    const today = await card(9);
    expect(today).toMatch(/Day <!-- -->9<span[^>]*> · today<\/span>/);
    expect(today).toMatch(/aria-label="Earlier Legend day"(?![^>]*disabled)/);
    expect(today).toMatch(/aria-label="Later Legend day" disabled/);
    // Day 1 has no earlier day; a data service without day numbers, no button.
    expect(await card(1)).toMatch(/aria-label="Earlier Legend day" disabled/);
    const unnumbered = await card(null);
    expect(unnumbered).not.toContain("Legend day");
    expect(unnumbered).toContain("· today · 0 of 8");
  });

  it("shows the earlier day the dashboard keeps above the card", async () => {
    requestJson.mockResolvedValueOnce(DAY_3);
    const day3 = await getPlayerBases(TAG, 3);
    const card = (read: BasesDay["read"]) =>
      render(
        createElement(OpponentsCard, {
          dayNumber: 9,
          days: { chosen: 3, read, choose: () => {} },
          rows: [],
          timeZone: "UTC",
        }),
      );
    const shown = await card(new Map([[3, day3]]));
    expect(shown).toMatch(/Day <!-- -->3<\/span>/);
    expect(shown).toMatch(/aria-label="Later Legend day"(?![^>]*disabled)/);
    expect(shown).toContain("Typical");
    // Two defenses that day: too few to rate, and it says how many.
    expect(shown).toContain("only 2 defenses");
    expect(await card(new Map())).toContain("Loading Day 3…");
    expect(await card(new Map([[3, null]]))).toContain(
      "Day 3&#x27;s bases couldn&#x27;t be read.",
    );
  });
});

describe("earlier day read", () => {
  const readResource = signedInResource(loader, "bases");

  it("loads the chosen day for a signed-in user while the dashboard is on", async () => {
    requestJson.mockResolvedValueOnce(DAY_3);
    const result = await readResource("day=3");
    expect(result.status).toBe(200);
    expect(result.data).toMatchObject({
      bases: { dayNumber: 3, rows: [{ tag: "#8PP" }] },
    });

    requestJson.mockRejectedValueOnce(new Error("down"));
    expect((await readResource("day=3")).data).toEqual({
      bases: null,
    });

    for (const query of ["day=0", "day=2.5", ""])
      expect((await readResource(query)).status).toBe(400);

    requestJson.mockRejectedValueOnce(
      new PythonApiError(422, { detail: "Day outside the supplied Season" }),
    );
    expect((await readResource("day=29")).status).toBe(400);
    expect(requestJson).toHaveBeenLastCalledWith(
      "/v1/players/%232PP/bases?day=29",
      expect.objectContaining({ method: "GET" }),
    );

    readLoginIdentity.mockResolvedValueOnce(null);
    expect((await readResource("day=3")).status).toBe(401);

    vi.stubEnv("CLASHLENS_DASHBOARD_ENABLED", "");
    expect((await readResource("day=3")).status).toBe(404);
  });
});
