import { describe, expect, it } from "vitest";

import {
  isInappropriateName,
  normalizeDisplayName,
  normalizeGroupName,
  normalizeUsername,
  RESERVED_USERNAMES,
} from "../../app/lib/account-validation";

describe("username early validation", () => {
  it("accepts the Python username shape", () => {
    expect(normalizeUsername("nova")).toBe("nova");
    expect(normalizeUsername("  Nova_88  ")).toBe("nova_88");
    expect(normalizeUsername("a1_b2c3")).toBe("a1_b2c3");
  });

  it.each([
    "ab",
    "a",
    "1nova",
    "_nova",
    "nova-name",
    "nova name",
    "nova!",
    "n".repeat(33),
    "Ünïcode",
  ])("rejects invalid username %j", (name) => {
    expect(normalizeUsername(name)).toBeNull();
  });

  it("rejects every reserved username", () => {
    for (const reserved of RESERVED_USERNAMES) {
      expect(normalizeUsername(reserved), reserved).toBeNull();
      expect(normalizeUsername(reserved.toUpperCase()), reserved).toBeNull();
    }
  });
});

describe("display and group name early validation", () => {
  it("accepts one-to-eighty normalized characters", () => {
    expect(normalizeDisplayName("Nova")).toBe("Nova");
    expect(normalizeDisplayName("  Nova One  ")).toBe("Nova One");
    expect(normalizeDisplayName("Míra")).toBe("Míra");
    expect(normalizeGroupName("My clan team")).toBe("My clan team");
    expect(normalizeDisplayName("n".repeat(80))).toHaveLength(80);
  });

  it("rejects empty, oversized, and control-character names", () => {
    expect(normalizeDisplayName("")).toBeNull();
    expect(normalizeDisplayName("   ")).toBeNull();
    expect(normalizeDisplayName("n".repeat(81))).toBeNull();
    expect(normalizeDisplayName("bad\u0000name")).toBeNull();
    expect(normalizeDisplayName("bad\u0007name")).toBeNull();
    expect(normalizeDisplayName("bad\u202ename")).toBeNull();
    expect(normalizeGroupName("")).toBeNull();
    expect(normalizeGroupName("n".repeat(81))).toBeNull();
  });
});

describe("strict inappropriate-name early feedback", () => {
  it.each([
    "fuck",
    "shithead",
    "killer_rapist",
    "fuck3r",
    "sh1t",
    "f@ggot",
    "wh0re",
    "pr0n",
    "g00k",
    "a55hole",
    "kys_now",
    "Nova the Fvcker",
    "my sh*t group",
    "  Fvck3r  ",
  ])("rejects %j before username normalization", (name) => {
    expect(isInappropriateName(name)).toBe(true);
  });

  it.each(["Nova", "Clash Heroes", "legend_pusher_88", "Míra"])("accepts %j", (name) => {
    expect(isInappropriateName(name)).toBe(false);
  });
});
