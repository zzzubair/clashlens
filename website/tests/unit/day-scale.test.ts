import { describe, expect, it } from "vitest";

import { dayBar, rowScale } from "../../app/lib/day-bars";

describe("daily bars' own scale per row", () => {
  it("lets the row's biggest gain or loss reach the band's edge, from zero in the middle", () => {
    // Gains up to +112 and one loss of 150, as a player with one bad day.
    const scale = rowScale([112, 80, 35, -20, -150]);
    expect(scale).toBe(150);
    expect(dayBar(-150, scale)).toBe("50%");
    expect(dayBar(75, scale)).toBe("25%");
  });
});
