import { expect, it } from "vitest";

import { elapsedUnits, formatAge, shortAge, updatedAgo } from "../../app/lib/age-format";
import { dayRange, utcDate } from "../../app/lib/date-format";
import { dayBar, rowScale } from "../../app/lib/day-bars";
import { legendDayDate } from "../../app/lib/legend-log-data";
import { rankMovement } from "../../app/lib/rank-movement";

it("keeps UTC labels, September spelling and same-month and cross-month ranges", () => {
  expect(utcDate("2026-09-01T00:30:00+02:00")).toBe("31 Aug");
  expect(utcDate("2026-09-01", { weekday: true })).toBe("Tue 1 Sep");
  expect(legendDayDate("2026-09-01")).toBe("1 Sep 2026");
  expect(legendDayDate("invalid")).toBe("Date unavailable");
  expect(dayRange(["2026-09-22", "2026-09-28"])).toBe("22–28 Sep");
  expect(dayRange(["2026-09-29", "2026-10-05"])).toBe("29 Sep – 5 Oct");
  expect(dayRange([])).toBeNull();
});

it("keeps long and short ages and the overlay's rounding distinct", () => {
  expect(formatAge(59)).toBe("less than 1 minute");
  expect(formatAge(60)).toBe("1 minute");
  expect(shortAge(60)).toBe("1 min");
  expect(formatAge(3600)).toBe("1 hour");
  expect(formatAge(86400)).toBe("1 day");
  expect(elapsedUnits(119).minutes).toBe(1);
  expect(elapsedUnits(119, "round").minutes).toBe(2);
  expect(elapsedUnits(5400, "round").hours).toBe(2);
  expect(updatedAgo(0, 119 * 1000)).toBe("updated 1 min ago");
  expect(updatedAgo(0, 119 * 60000)).toBe("updated 119 min ago");
  expect(updatedAgo(0, 120 * 60000)).toBe("updated 2 h ago");
  expect(updatedAgo(null, 0)).toBeNull();
});

it("keeps gain-bar minimums and unknown, unchanged and falling rank comparisons", () => {
  expect(rowScale([0.5, null])).toBe(1);
  expect(dayBar(0.5, rowScale([0.5], 0))).toBe("50%");
  expect(rankMovement(4, null)).toBeNull();
  expect(rankMovement(4, 4)).toBe(0);
  expect(rankMovement(4, 2)).toBe(-2);
});
