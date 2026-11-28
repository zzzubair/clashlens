import DOMAIN from "../../../testdata/w6-domain-contract.json";
import { CALENDAR } from "../fixtures/player-route-data";
import { describe, expect, it } from "vitest";

import {
  mapAccount,
  mapGroupDeleteResult,
  mapGroupResult,
  mapGroupPlayer,
  mapGroups,
  mapPublicUser,
  mapSummary,
  mapVerificationResult,
} from "../../app/lib/account-contracts";

describe("Python account response mappers", () => {
  const account = {
    username: "nova",
    display_name: "Nova",
    preferences: {},
    providers: [],
  };
  it.each([
    { username: "nova", display_name: "Nova" },
    { ...account, username: "" },
    { ...account, preferences: "x" },
    { ...account, preferences: [] },
    { ...account, providers: [7] },
    null,
  ])("rejects malformed account %j", (payload) => {
    expect(mapAccount(payload)).toBeNull();
  });

  it("maps the summary and public user payloads", () => {
    const payload = {
      username: "nova",
      display_name: "Nova",
      verified_players: [
        { tag: "#2PP", name: "Nova" },
        { tag: "#2PQ", name: null },
      ],
      default_player: "#2PQ",
      next_default_player: "#2PP",
    };
    expect(mapSummary(payload)).toEqual({
      username: "nova",
      displayName: "Nova",
      verifiedPlayers: [
        { tag: "#2PP", name: "Nova" },
        { tag: "#2PQ", name: null },
      ],
      defaultPlayer: "#2PQ",
      nextDefaultPlayer: "#2PP",
    });
    // A default that is not one of the verified players is never shown.
    expect(mapSummary({ ...payload, default_player: "#9RR" })?.defaultPlayer).toBeNull();
    expect(
      mapSummary({ ...payload, next_default_player: "#9RR" })?.nextDefaultPlayer,
    ).toBeNull();
    expect(mapSummary({ ...payload, next_default_player: 7 })).toBeNull();
  });

  it("maps each public profile card and rejects a malformed one", () => {
    const card = {
      tag: "#2PP",
      name: "Nova",
      clan: "Night Owls",
      state: "tracking",
      reason: null,
      trophies: 5300,
      season_reset_pending: false,
      rank: 12,
      league: null,
      today: { net: -8, attacks: 5, defenses: 3 },
    };
    const season0 = {
      ...card,
      tag: "#2PQ",
      name: null,
      clan: null,
      reason: "no_legend_battles",
      trophies: null,
      rank: null,
      today: null,
    };
    const notInLegend = {
      ...season0,
      tag: "#8PY",
      state: "not_in_legend",
      reason: null,
      league: "Electro League 33",
      left_legend_i: {
        left_at: "2026-10-12T05:00:00Z",
        last_day_number: 7,
        trophies: 4684,
      },
    };
    const user = { username: "nova", display_name: "Nova", calendar: CALENDAR };
    expect(
      mapPublicUser({ ...user, verified_players: [card, season0, notInLegend] }),
    ).toEqual({
      username: "nova",
      displayName: "Nova",
      calendar: CALENDAR,
      verifiedPlayers: [
        {
          tag: "#2PP",
          name: "Nova",
          clan: "Night Owls",
          state: "tracking",
          reason: null,
          trophies: 5300,
          seasonResetPending: false,
          rank: 12,
          league: null,
          today: { net: -8, attacks: 5, defenses: 3 },
          leftLegendI: null,
        },
        {
          tag: "#2PQ",
          name: null,
          clan: null,
          state: "tracking",
          reason: "no_legend_battles",
          trophies: null,
          seasonResetPending: false,
          rank: null,
          league: null,
          today: null,
          leftLegendI: null,
        },
        {
          tag: "#8PY",
          name: null,
          clan: null,
          state: "not_in_legend",
          reason: null,
          trophies: null,
          seasonResetPending: false,
          rank: null,
          league: "Electro League 33",
          today: null,
          leftLegendI: {
            leftAt: "2026-10-12T05:00:00Z",
            lastDayNumber: 7,
            trophies: 4684,
          },
        },
      ],
    });
    for (const broken of [
      { ...card, state: "ranked" },
      { ...card, reason: "other" },
      { ...card, rank: 0 },
      { ...card, league: 33 },
      { ...card, trophies: "5300" },
      { ...card, today: { net: 1, attacks: -1, defenses: 0 } },
      { tag: "#2PP", name: "Nova" },
    ]) {
      expect(mapPublicUser({ ...user, verified_players: [broken] })).toBeNull();
    }
    // The cards' today numbers need the day they were read in.
    expect(
      mapPublicUser({ ...user, calendar: undefined, verified_players: [] }),
    ).toBeNull();
  });

  it("rejects malformed summary and public user payloads", () => {
    expect(
      mapSummary({ username: "nova", display_name: "Nova", verified_players: [{}] }),
    ).toBeNull();
    expect(
      mapSummary({
        username: "nova",
        display_name: "Nova",
        verified_players: [{ tag: "#bad", name: null }],
      }),
    ).toBeNull();
    expect(
      mapPublicUser({ username: "nova", display_name: "Nova", verified_players: "x" }),
    ).toBeNull();
    expect(mapSummary({})).toBeNull();
  });

  it("maps group lists, results, and deletion results", () => {
    const group = {
      group_id: "0e4e5f1a-8d4c-4b6e-9f1a-2b3c4d5e6f70",
      name: "Push team",
      tags: ["#2PP", "#2PL"],
    };
    const players = [
      { tag: "#2PP", name: "Nova", trophies: 5400, state: "tracking" },
      { tag: "#2PL", name: null, trophies: null, state: "not_in_legend" },
    ];
    const season = "1791176400";
    const list = (groups: unknown) =>
      mapGroups({ calendar: CALENDAR, limits: DOMAIN.groups, season, groups });
    const createdAt = "2026-10-01T10:00:00+00:00";
    expect(list([{ ...group, players, created_at: createdAt }])).toEqual({
      calendar: CALENDAR,
      limits: DOMAIN.groups,
      season,
      groups: [
        {
          groupId: group.group_id,
          name: "Push team",
          tags: ["#2PP", "#2PL"],
          players: players.map((player) => ({ ...player, seasonResetPending: false })),
          createdAt,
        },
      ],
    });
    // Older group responses lack a creation date.
    expect(list([{ ...group, players }])?.groups[0]).toMatchObject({ createdAt: null });
    // Without the Season, an open page could not tell when its trophies expire.
    expect(mapGroups({ groups: [{ ...group, players }] })).toBeNull();
    for (const invalid of [
      [{ ...group, players, created_at: "soon" }],
      [group],
      [{ ...group, players: [{ ...players[0], state: "gone" }] }],
      [{ ...group, players, group_id: "not-a-uuid" }],
      [{ ...group, players, tags: ["#bad"] }],
      "x",
    ])
      expect(list(invalid)).toBeNull();
    expect(mapGroupResult(group)).toEqual({
      groupId: group.group_id,
      name: "Push team",
      tags: ["#2PP", "#2PL"],
    });
    expect(mapGroupResult({ ...group, name: "" })).toBeNull();
    expect(mapGroupDeleteResult({ deleted: true, group_id: "x" })).toBeNull();
    expect(mapGroupDeleteResult({ deleted: "yes", group_id: group.group_id })).toBeNull();
  });

  it("preserves the Season wait in member and add responses", () => {
    const waiting = {
      tag: "#2PP",
      name: "Nova",
      trophies: null,
      state: "tracking",
      season_reset_pending: true,
    };
    expect(mapGroupPlayer(waiting)).toMatchObject({
      trophies: null,
      seasonResetPending: true,
    });
    expect(mapGroupPlayer({ ...waiting, season_reset_pending: "true" })).toBeNull();
  });

  it.each([
    { status: "already_linked", tag: "#2PP" },
    { status: "verification_unavailable", tag: "#2PY" },
    { status: "in_progress", tag: "#2PP" },
  ])("maps verification outcome %j", (outcome) => {
    expect(mapVerificationResult(outcome)).toEqual(outcome);
  });

  it("rejects malformed verification payloads", () => {
    expect(mapVerificationResult({ status: "linked" })).toBeNull();
    expect(mapVerificationResult({ status: "mystery", tag: "#2PP" })).toBeNull();
    expect(mapVerificationResult({ status: "linked", tag: "#bad" })).toBeNull();
    expect(
      mapVerificationResult({
        status: "support_required",
        tag: "#2PL",
        verification_request_id: "not-a-uuid",
      }),
    ).toEqual({ status: "support_required", tag: "#2PL" });
    expect(mapVerificationResult(null)).toBeNull();
  });
});
