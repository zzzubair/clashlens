import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { loader } from "../../app/routes/player-day-image";
import { clearPublicRefreshLimits } from "../../app/server/abuse.server";
import { loginConfig } from "../fixtures/login-config";

const ORIGIN = "https://clashlens.example";
const PNG = Uint8Array.of(0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0xff);
const mocks = vi.hoisted(() => ({
  getWebsiteConfig: vi.fn(),
  readLoginIdentity: vi.fn(),
}));

vi.mock("../../app/server/config.server", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../app/server/config.server")>();
  return { ...actual, getWebsiteConfig: mocks.getWebsiteConfig };
});

vi.mock("../../app/server/actions.server", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../app/server/actions.server")>();
  return { ...actual, readLoginIdentity: mocks.readLoginIdentity };
});

const api = vi.fn<(url: URL) => Promise<Response>>();
const signedInAs = (providerSubject: string) =>
  mocks.readLoginIdentity.mockResolvedValue({ provider: "google", providerSubject });
const get = (tag = "#2PP", query = "?theme=light") =>
  loader({
    request: new Request(
      `${ORIGIN}/resources/players/${encodeURIComponent(tag)}/day-image${query}`,
    ),
    params: { tag },
    context: {},
  } as unknown as Parameters<typeof loader>[0]);

beforeEach(() => {
  clearPublicRefreshLimits();
  vi.stubEnv("CLASHLENS_PYTHON_API_URL", "http://python-fixture.test/");
  vi.stubEnv(
    "CLASHLENS_PYTHON_HMAC_SECRET_B64",
    "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
  );
  vi.stubEnv("CLASHLENS_DASHBOARD_ENABLED", "true");
  vi.stubEnv("CLASHLENS_DAY_IMAGE_ENABLED", "true");
  vi.stubGlobal("fetch", api);
  api.mockReset();
  mocks.readLoginIdentity.mockReset();
  api.mockImplementation(
    async () => new Response(PNG, { headers: { "content-type": "image/png" } }),
  );
  mocks.getWebsiteConfig.mockReturnValue(loginConfig(ORIGIN));
  signedInAs("11223344556677889900");
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

it("gives a signed-in user the day card to paste anywhere (issue #742)", async () => {
  const image = await get("#2pp", "?theme=dark");
  expect(image.status).toBe(200);
  expect(new Uint8Array(await image.arrayBuffer())).toEqual(PNG);
  expect(image.headers.get("Content-Type")).toBe("image/png");
  expect(image.headers.get("Cache-Control")).toBe("no-store");
  expect(api.mock.calls.map(([url]) => url.href)).toEqual([
    "http://python-fixture.test/v1/players/%232PP/day-image?theme=dark",
  ]);
});

it.each(["CLASHLENS_DASHBOARD_ENABLED", "CLASHLENS_DAY_IMAGE_ENABLED"])(
  "does not exist, whoever asks, while %s is off (issue #742)",
  async (name) => {
    vi.stubEnv(name, "");
    expect((await get()).status).toBe(404);
    expect(mocks.readLoginIdentity).not.toHaveBeenCalled();
    expect(api).not.toHaveBeenCalled();
  },
);

it("asks for no picture for a visitor, a bad tag or an unknown theme", async () => {
  expect((await get("2PP!")).status).toBe(400);
  expect((await get("#2PP", "?theme=blue")).status).toBe(400);
  expect((await get("#2PP", "")).status).toBe(400);
  mocks.readLoginIdentity.mockResolvedValue(null);
  expect((await get()).status).toBe(401);
  expect(api).not.toHaveBeenCalled();
});

it("stops one login after 6 pictures in a minute, and nobody else", async () => {
  for (let count = 0; count < 6; count += 1) expect((await get()).status).toBe(200);
  expect((await get()).status).toBe(429);
  expect(api).toHaveBeenCalledTimes(6);
  signedInAs("another-login");
  expect((await get()).status).toBe(200);
});

it.each([
  [404, "day_not_found", 404],
  [503, "busy", 503],
  [200, "not a picture", 503],
])("answers no picture when the API answers %i %s", async (status, error, shown) => {
  api.mockImplementation(async () => Response.json({ error }, { status }));
  const image = await get();
  expect(image.status).toBe(shown);
  expect(await image.text()).toBe("");
});
