import { renderPlayerRoute, playerRouteData } from "../fixtures/player-route";
import { playerPage } from "../fixtures/player-route-data";
import { describe, expect, it } from "vitest";

import type { RefreshState, WebsiteErrorResponse } from "../../app/lib/contracts";
import { type loader as playerLoader } from "../../app/routes/player";

const TAG = "#2PP";
const OBSERVED_AT = "2026-08-06T12:00:00Z";
const PLAYER = playerPage({ observedAt: OBSERVED_AT });

async function refreshMessage(
  state: RefreshState,
  refreshError: WebsiteErrorResponse | null = null,
) {
  const data: Awaited<ReturnType<typeof playerLoader>> = playerRouteData({
    player: PLAYER,
    refreshStatus: {
      kind: "refresh-status",
      workId: "work_1",
      tag: TAG,
      state,
      progressPercent: state === "complete" ? 100 : 0,
      message: state,
      publishedAt: null,
      player: null,
    },
    refreshError,
  });
  const html = await renderPlayerRoute(data, "");
  return html.split('aria-label="Player refresh"')[1].split("</section>")[0];
}

describe("player refresh message", () => {
  it.each(["failed", "unavailable"] as const)(
    "says %s work could not refresh and saved results are shown",
    async (state) => {
      const message = await refreshMessage(state);
      expect(message).toContain(
        "Couldn&#x27;t refresh right now. Showing saved results.",
      );
      expect(message).not.toContain("Updated.");
    },
  );

  it("says Updated. only once the refresh completed", async () => {
    expect(await refreshMessage("complete")).toContain("Updated.");
    expect(await refreshMessage("queued")).toContain("Refreshing…");
  });

  it("replaces Refreshing… once the status read failed", async () => {
    const message = await refreshMessage("running", {
      error: { code: "unavailable", message: "Unavailable." },
    });
    expect(message).toContain("Couldn&#x27;t refresh right now. Showing saved results.");
    expect(message).not.toContain("Refreshing…");
  });
});
