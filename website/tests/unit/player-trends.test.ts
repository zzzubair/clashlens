import { describe, expect, it } from "vitest";
import { mapTrophyTrends } from "../../app/services/player-facts.server";

describe("player trophy trends from Python", () => {
  it("rejects a missing trend window", () =>
    expect(() =>
      mapTrophyTrends({ "7": { span: 7, counted: 0, total: null } }),
    ).toThrow());
});
