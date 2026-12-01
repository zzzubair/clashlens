import { createElement } from "react";
import { renderToString } from "react-dom/server";
import {
  createStaticHandler,
  createStaticRouter,
  StaticRouterProvider,
} from "react-router";
import { expect, it } from "vitest";

import { DISCORD_INVITE_URL } from "../../app/lib/discord";
import type { RootLoaderData } from "../../app/lib/root-data";
import App from "../../app/root";
import { SiteFoot } from "../../app/ui/shell";

const SIGNED_OUT: RootLoaderData = {
  loggedIn: false,
  accountLabel: null,
  accountUsername: null,
  logoutIdempotencyKey: null,
  loginKey: null,
  updateStatus: null,
};
const SIGNED_IN: RootLoaderData = {
  ...SIGNED_OUT,
  loggedIn: true,
  accountLabel: "Lens Scout",
  accountUsername: "lens_scout",
  logoutIdempotencyKey: "logout-key",
};

async function render(data: RootLoaderData, path = "/") {
  const handler = createStaticHandler([
    { id: "root", path: "*", loader: () => data, Component: App },
  ]);
  const context = await handler.query(new Request(`https://clashlens.example${path}`));
  if (context instanceof Response) throw new Error("unexpected response");
  return renderToString(
    createElement(StaticRouterProvider, {
      router: createStaticRouter(handler.dataRoutes, context),
      context,
      hydrate: false,
    }),
  );
}

const part = (html: string, re: RegExp) => re.exec(html)![0];
const bar = (html: string) => part(html, /<header class="bar"[\s\S]*?<\/header>/);
const topTabs = (html: string) => part(html, /<nav class="bar-nav"[\s\S]*?<\/nav>/);
const bottomTabs = (html: string) => part(html, /<nav class="tabbar"[\s\S]*?<\/nav>/);
const words = (nav: string) =>
  [...nav.matchAll(/<a [^>]*>([^<]+)<\/a>/g)].map((m) => m[1]);

it("names the main pages along the top and, on phones, along the bottom with Home first", async () => {
  const html = await render({ ...SIGNED_OUT, crewsEnabled: true });
  expect(words(topTabs(html))).toEqual(["Rankings", "Armies", "Crews", "Watchlists"]);
  expect(words(bottomTabs(html))).toEqual([
    "Home",
    "Rankings",
    "Armies",
    "Crews",
    "Watchlists",
  ]);
  expect(bar(html)).toContain('aria-label="Clash Lens home"');
  // With Crews switched off its tab goes from both bars.
  const off = await render(SIGNED_OUT);
  expect(words(topTabs(off))).toEqual(["Rankings", "Armies", "Watchlists"]);
  expect(words(bottomTabs(off))).toEqual(["Home", "Rankings", "Armies", "Watchlists"]);
});

it("signed out offers Sign in back to this page", async () => {
  const signIn = (html: string) =>
    /href="([^"]*)" data-discover="true">Sign in<\/a>/.exec(bar(html))?.[1] ?? null;
  expect(signIn(await render(SIGNED_OUT, "/players/%232PP"))).toBe(
    "/login?returnPath=%2Fplayers%2F%25232PP",
  );
  expect(signIn(await render(SIGNED_OUT, "/leaderboards/tracked?day=12"))).toBe(
    "/login?returnPath=%2Fleaderboards%2Ftracked%3Fday%3D12",
  );
  expect(signIn(await render(SIGNED_OUT, "/?saved=logout"))).toBe(
    "/login?returnPath=%2F",
  );
  expect(signIn(await render(SIGNED_OUT, "/?logout=unrecorded"))).toBe(
    "/login?returnPath=%2F",
  );
  // From Create account it passes on where the Clasher was going; on Sign in itself it hides.
  expect(signIn(await render(SIGNED_OUT, "/signup"))).toBe("/login");
  expect(
    signIn(await render(SIGNED_OUT, "/signup?returnPath=%2Fcrews%2Fjoin%2Fabc")),
  ).toBe("/login?returnPath=%2Fcrews%2Fjoin%2Fabc");
  expect(signIn(await render(SIGNED_OUT, "/login?returnPath=%2Fcrews"))).toBeNull();
  expect(bar(await render(SIGNED_OUT))).not.toContain("Sign out");
});

it("keeps one theme switch and one search, both in the top bar, named for screen readers", async () => {
  const html = await render(SIGNED_OUT);
  expect(html.match(/aria-label="Switch to night sky"/g)).toHaveLength(1);
  expect(bar(html)).toContain('aria-label="Find a player"');
  expect(bottomTabs(html)).not.toContain("night sky");
});

it("marks the open page's tab, and no tab on a player's page", async () => {
  const current = (nav: string) =>
    [...nav.matchAll(/<a aria-current="page" href="([^"]+)"/g)].map((m) => m[1]);
  const watchlist = await render(SIGNED_IN, "/account/watchlists/g1");
  expect(current(topTabs(watchlist))).toEqual(["/account/watchlists"]);
  expect(current(bottomTabs(watchlist))).toEqual(["/account/watchlists"]);
  expect(current(bottomTabs(await render(SIGNED_IN, "/")))).toEqual(["/"]);
  const player = await render({ ...SIGNED_IN, crewsEnabled: true }, "/players/%232PP");
  expect(player).not.toContain('aria-current="page"');
});

it("signed in puts the profile, tools, Settings and Sign out behind one account button", async () => {
  const html = bar(await render(SIGNED_IN));
  const menu = part(html, /<details class="pop"[\s\S]*?<\/details>/);
  expect(menu).toContain('aria-label="Account: Lens Scout"');
  const links = [
    ...menu.matchAll(/<a href="([^"]+)" data-discover="true">([^<]+)</g),
  ].map(([, href, label]) => [href, label]);
  expect(links).toEqual([
    ["/users/lens_scout", "Your profile"],
    ["/account/discord-alerts", "Discord alerts"],
    ["/account/obs-overlay", "Stream overlay"],
    ["/account/settings", "Settings"],
  ]);
  expect(menu).toContain('action="/logout"');
  expect(menu).toContain('value="logout-key"');
  expect(menu).toContain(">Sign out</button>");
  expect(html).not.toContain(">Sign in<");
});

it("links Discord from the footer in a new tab, saying so", () => {
  const foot = renderToString(createElement(SiteFoot, { analyticsButton: null }));
  expect(foot).toContain(`href="${DISCORD_INVITE_URL}" target="_blank"`);
  expect(foot).toContain("opens in a new tab");
});
