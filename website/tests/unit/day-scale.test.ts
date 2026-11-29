import { describe, expect, it } from "vitest";

import { dayBar, rowScale } from "../../app/lib/day-bars";
import { utcDate, dayRange } from "../../app/lib/date-format";

describe("daily bars' own scale per row", () => {
  it("lets a loss bigger than any gain set the row's scale", () => {
    const scale = rowScale([112, 80, 35, -20, -150]);
    expect(scale).toBe(150);
    expect(dayBar(-150, scale)).toBe("50%");
    expect(dayBar(75, scale)).toBe("25%");
  });

  it("keeps an empty row dividing", () => {
    expect(rowScale([])).toBe(1);
    expect(rowScale([null, 0])).toBe(1);
    expect(dayBar(0, rowScale([]))).toBe("0%");
  });

  it("names the days once, the month once when they share it", () => {
    expect(dayRange(["2026-10-22T05:00:00Z", "2026-10-28T05:00:00Z"])).toBe("22–28 Oct");
    expect(dayRange(["2026-09-29T05:00:00Z", "2026-10-05T05:00:00Z"])).toBe(
      "29 Sep – 5 Oct",
    );
    expect(dayRange([])).toBeNull();
    expect(utcDate("2026-09-29T05:00:00Z")).toBe("29 Sep");
  });
});
