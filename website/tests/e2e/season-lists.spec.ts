import { expect, test } from "@playwright/test";

import { refuseRefreshes } from "./helpers/worst-case-player";

test("official lists fill recent and older finishes without inventing daily results", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await refuseRefreshes(page);
  await page.goto("/players/%232PP");
  const older = page.getByRole("region", { name: "Older history", exact: true });
  await older.getByText("Older history", { exact: true }).click();
  const table = older.getByRole("table");
  const august = table.getByRole("row", { name: /13 Jul – 9 Aug 2026/ });
  await expect(august.getByRole("cell")).toHaveText(["#1", "5,856"]);
  await expect(table).not.toContainText("4 Oct 2026");
  await expect(older).not.toContainText("ClashKing");

  const menu = page.getByRole("combobox", { name: "Season", exact: true });
  await menu.selectOption({ label: "7 Sep – 4 Oct 2026" });
  const season = page.getByRole("region", { name: "7 Sep – 4 Oct 2026" });
  await expect(season.getByText("#1", { exact: true })).toBeVisible();
  await expect(season.getByText("5,912", { exact: true })).toBeVisible();
  await expect(season.getByText("Hit rate")).toHaveCount(0);

  await page.goto("/players/%23Q0002");
  await older.getByText("Older history", { exact: true }).click();
  await expect(august.getByRole("cell")).toHaveText(["#2", "5,830"]);
  const november = table.getByRole("row", { name: /2 Nov – 29 Nov 2026/ });
  await expect(november.getByRole("cell")).toHaveText(["#1", "6,044"]);
  await expect(november.getByLabel("From ClashKing")).toBeVisible();
  await expect(menu.getByRole("option", { name: "2 Nov – 29 Nov 2026" })).toHaveCount(0);
  const saved = table.getByRole("row", { name: /Sep 2025/ });
  await expect(saved.getByRole("cell")).toHaveText(["#399", "6,232"]);
  await expect(saved.getByLabel("From ClashKing")).toBeVisible();
  await expect(older.getByRole("link", { name: "ClashKing" })).toHaveAttribute(
    "href",
    "https://clashk.ing",
  );
});
