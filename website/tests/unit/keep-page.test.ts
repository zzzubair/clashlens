import { createElement } from "react";
import { renderToString } from "react-dom/server";
import {
  createMemoryRouter,
  data,
  redirect,
  UNSAFE_FrameworkContext,
  type MiddlewareFunction,
} from "react-router";
import { expect, it, vi } from "vitest";

import {
  LOGGED_OUT,
  keepPageOnLostConnection,
  preloadOpeningPage,
  RETRY_DEADLINE_MS,
  rememberShownPage,
  retryShownPage,
  usePreloadInlineAnswerCode,
} from "../../app/lib/keep-page";
import {
  CARDS_FROM_LOAD,
  cardRefreshStep,
  stalledCards,
} from "../../app/components/DashboardState";

vi.mock("../../app/details.css?url", () => ({ default: "/assets/details.css" }));

const PAGE = "/players/%23LY2QQ9L9Q";
const GROUPS = "/account/groups";
const UNAVAILABLE = {
  error: {
    code: "unavailable",
    message: "Saved data is still available, but the live service is unavailable.",
  },
};

// A page whose next read fails the way a phone's does after waking.
async function openPage(failure: () => unknown, path = PAGE) {
  const read = (data: unknown) => {
    let reads = 0;
    return () => {
      reads += 1;
      if (reads > 1) {
        const failed = failure();
        if (failed instanceof Promise) return failed;
        throw failed;
      }
      return data;
    };
  };
  const router = createMemoryRouter(
    [
      {
        id: "root",
        path: "/",
        middleware: [keepPageOnLostConnection as MiddlewareFunction],
        loader: read({ loggedIn: true, accountLabel: "A" }),
        children: [
          { id: "player", path: "players/:tag", loader: read({ trophies: 5_014 }) },
          {
            id: "groups",
            path: "account/groups",
            loader: read({ groups: ["A's group"] }),
          },
          {
            id: "refresh",
            path: "resources/players/:tag/refresh",
            // The website's data read hands a failed submission back wrapped.
            action: () => {
              throw data(failure());
            },
          },
          { id: "logout", path: "logout", action: () => redirect("/") },
          {
            id: "home",
            index: true,
            loader: (() => {
              const page = read({ players: ["#LY2QQ9L9Q"] });
              return ({ request }: { request: Request }) => {
                if (new URL(request.url).searchParams.has("cards")) throw failure();
                return page();
              };
            })(),
          },
        ],
      },
    ],
    { initialEntries: [path] },
  );
  await new Promise<void>((resolve) => {
    if (router.state.initialized) resolve();
    else router.subscribe((state) => state.initialized && resolve());
  });
  rememberShownPage(path);
  return router;
}

// What a page's fetcher would show once its request settles.
async function fetched(
  router: ReturnType<typeof createMemoryRouter>,
  key: string,
  start: () => Promise<void>,
) {
  let data: unknown;
  const stop = router.subscribe((state) => {
    const fetcher = state.fetchers.get(key);
    if (fetcher?.state === "idle") data = fetcher.data;
  });
  await start();
  stop();
  return data;
}

it.each([
  ["the phone is offline", () => new TypeError("Load failed")],
  // The browser's data read turns a proxy's error page into this shape.
  [
    "a proxy answers instead",
    () => ({ status: 502, statusText: "Bad Gateway", internal: false, data: "" }),
  ],
  ["the answer is cut off", () => new Error("Unable to decode turbo-stream response")],
])("keeps the shown profile when a re-read fails because %s", async (_, failure) => {
  const router = await openPage(failure);
  await router.revalidate();
  expect(router.state.errors).toBeNull();
  expect(router.state.loaderData.player).toEqual({ trophies: 5_014 });
  expect(router.state.loaderData.root).toEqual(LOGGED_OUT);
});

it("still shows a real page error from a re-read", async () => {
  const router = await openPage(() => new Error("bad data"));
  await router.revalidate();
  expect(router.state.errors).toEqual({ root: new Error("bad data") });
});

it("does not keep old data for a page that was never shown", async () => {
  const router = await openPage(() => new TypeError("Load failed"));
  await router.navigate("/");
  rememberShownPage("/");
  await router.navigate(PAGE);
  expect(router.state.errors).toEqual({ root: new TypeError("Load failed") });
});

it.each([
  [
    "a sign-in check refuses",
    () => ({ status: 503, statusText: "", internal: false, data: "" }),
  ],
  ["the phone is offline", () => new TypeError("Load failed")],
])(
  "never keeps an account page when its re-read fails because %s",
  async (_, failure) => {
    const router = await openPage(failure, GROUPS);
    await router.revalidate();
    expect(router.state.errors).toEqual({ root: failure() });
    expect(router.state.loaderData.groups).toBeUndefined();
  },
);

it("shows Refresh as unavailable when its request loses the connection", async () => {
  const router = await openPage(() => new TypeError("Load failed"));
  const formData = new FormData();
  formData.set("idempotencyKey", "key");
  const answer = await fetched(router, "refresh", () =>
    router.fetch("refresh", "player", "/resources/players/%23LY2QQ9L9Q/refresh", {
      formMethod: "post",
      formData,
    }),
  );
  expect(answer).toEqual(UNAVAILABLE);
  expect(router.state.errors).toBeNull();
  expect(router.state.loaderData.player).toEqual({ trophies: 5_014 });
  expect(router.state.loaderData.root).toEqual(LOGGED_OUT);
});

// Without this code already downloaded, a first Refresh made offline makes
// React Router reload the page into the browser's offline screen.
it("has the page download the code for Refresh up front", () => {
  const route = (module: string, imports: string[] = []) => ({ module, imports });
  const manifest = {
    routes: {
      "routes/player": route("/assets/player.js"),
      "routes/player-search": route("/assets/player-search.js", ["/assets/shared.js"]),
      "routes/refresh": route("/assets/refresh.js"),
    },
  };
  function Page() {
    usePreloadInlineAnswerCode();
    return createElement("html", null, createElement("head"), createElement("body"));
  }
  const html = renderToString(
    createElement(
      UNSAFE_FrameworkContext.Provider,
      { value: { manifest } as never },
      createElement(Page),
    ),
  );
  const preloaded = [...html.matchAll(/<link rel="modulepreload" href="([^"]+)"/g)].map(
    (match) => match[1],
  );
  expect(preloaded).toEqual(["/assets/refresh.js"]);
});

it("asks for an opening page's code and styles together, and for none it has", () => {
  const manifest = {
    routes: {
      "routes/player": { module: "/assets/player.js", imports: ["/assets/log.js"] },
    },
  };
  const askedFor = (id: string, routeModules = {}) => {
    function Page() {
      preloadOpeningPage({ manifest, routeModules: { root: {}, ...routeModules } }, [
        { route: { id: "root" } },
        { route: { id } },
      ]);
      return createElement("html", null, createElement("head"), createElement("body"));
    }
    const html = renderToString(createElement(Page));
    return [...html.matchAll(/<link rel="(?:module)?preload" href="([^"]+)"/g)]
      .map((match) => match[1])
      .sort();
  };
  expect(askedFor("routes/player")).toEqual([
    "/assets/details.css",
    "/assets/log.js",
    "/assets/player.js",
  ]);
  expect(askedFor("routes/player", { "routes/player": {} })).toEqual([]);
});

it("shows the error again, not an empty page, on Back after a failed profile", async () => {
  const router = await openPage(() => new TypeError("Load failed"));
  await router.navigate("/players/%232PP");
  expect(router.state.errors).toEqual({ root: new TypeError("Load failed") });
  await router.navigate(-1);
  expect(router.state.location.pathname).toBe(PAGE);
  expect(router.state.errors).toEqual({ root: new TypeError("Load failed") });
});

it("keeps the shown dashboard when Try again on linked players loses the connection", async () => {
  const router = await openPage(() => new TypeError("Load failed"), "/");
  await retryShownPage(() => router.revalidate());
  expect(router.state.errors).toBeNull();
  expect(router.state.loaderData.home).toEqual({ players: ["#LY2QQ9L9Q"] });
});

it("never keeps the dashboard when its read after sign-out loses the connection", async () => {
  const router = await openPage(() => new TypeError("Load failed"), "/");
  const formData = new FormData();
  formData.set("idempotencyKey", "key");
  await router.navigate("/logout", { formMethod: "post", formData });
  expect(router.state.errors).toEqual({ root: new TypeError("Load failed") });
  expect(router.state.loaderData.home).toBeUndefined();
});

it("never keeps the dashboard on a background re-read that loses the connection", async () => {
  const router = await openPage(() => new TypeError("Load failed"), "/");
  await router.revalidate();
  expect(router.state.errors).toEqual({ root: new TypeError("Load failed") });
  expect(router.state.loaderData.home).toBeUndefined();
});

it("shows a dashboard card as unavailable when its Try again loses the connection", async () => {
  const router = await openPage(() => new TypeError("Load failed"), "/");
  const answer = await fetched(router, "card", () =>
    router.fetch("card", "home", "/?index&player=%23LY2QQ9L9Q&cards=goal"),
  );
  expect(answer).toEqual(UNAVAILABLE);
  expect(router.state.errors).toBeNull();
  expect(router.state.loaderData.home).toEqual({ players: ["#LY2QQ9L9Q"] });
});

it("shows a dashboard card as unavailable again when a second Try again loses the connection", async () => {
  const router = await openPage(() => new TypeError("Load failed"), "/");
  const card = "goal" as never;
  let state = CARDS_FROM_LOAD;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    state = cardRefreshStep(state, { type: "outdated", cards: [card] });
    state = cardRefreshStep(state, { type: "requested", cards: state.stale });
    const answer = await fetched(router, "card", () =>
      router.fetch("card", "home", "/?index&player=%23LY2QQ9L9Q&cards=goal"),
    );
    expect(answer).toEqual(UNAVAILABLE);
    state = cardRefreshStep(state, {
      type: "answered",
      answer: answer as never,
      tag: "#LY2QQ9L9Q",
    });
    expect(state.stale).toEqual([]);
    expect(state.refreshed).toEqual({ goal: null });
  }
});

it("gives linked-players Try again back when its re-read stalls past the deadline", async () => {
  const router = await openPage(() => new Promise(() => {}), "/");
  vi.useFakeTimers();
  try {
    let settled = false;
    void retryShownPage(() => router.revalidate()).then(() => {
      settled = true;
    });
    await vi.advanceTimersByTimeAsync(RETRY_DEADLINE_MS - 1);
    expect(settled).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(settled).toBe(true);
    expect(router.state.errors).toBeNull();
    expect(router.state.loaderData.home).toEqual({ players: ["#LY2QQ9L9Q"] });
  } finally {
    vi.useRealTimers();
  }
});

it("shows a stalled dashboard card as could not load, again on a second stalled Try again", () => {
  const card = "goal" as never;
  let state = CARDS_FROM_LOAD;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    state = cardRefreshStep(state, { type: "outdated", cards: [card] });
    state = cardRefreshStep(state, { type: "requested", cards: state.stale });
    state = cardRefreshStep(state, {
      type: "answered",
      answer: stalledCards(),
      tag: "#LY2QQ9L9Q",
    });
    expect(state.stale).toEqual([]);
    expect(state.refreshed).toEqual({ goal: null });
  }
});
