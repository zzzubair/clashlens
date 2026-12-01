import { describe, expect, it } from "vitest";

import { utcDate, dayRange } from "../../app/lib/date-format";

describe("day ranges", () => {
  it("names the days once, the month once when they share it", () => {
    expect(dayRange(["2026-10-22T05:00:00Z", "2026-10-28T05:00:00Z"])).toBe("22–28 Oct");
    expect(dayRange(["2026-09-29T05:00:00Z", "2026-10-05T05:00:00Z"])).toBe(
      "29 Sep – 5 Oct",
    );
    expect(dayRange([])).toBeNull();
    expect(utcDate("2026-09-29T05:00:00Z")).toBe("29 Sep");
  });
});
