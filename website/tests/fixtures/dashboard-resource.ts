import { afterEach, beforeEach, vi } from "vitest";
import { loginConfig } from "./login-config";

const resource = vi.hoisted(() => ({
  requestJson: vi.fn(),
  getWebsiteConfig: vi.fn(),
  readLoginIdentity: vi.fn(),
}));

vi.mock("../../app/services/python-transport.server", () => ({
  requestJson: resource.requestJson,
}));
vi.mock(import("../../app/server/config.server"), async (original) => ({
  ...(await original()),
  getWebsiteConfig: resource.getWebsiteConfig,
}));
vi.mock(import("../../app/server/actions.server"), async (original) => ({
  ...(await original()),
  readLoginIdentity: resource.readLoginIdentity,
}));

export const { requestJson, readLoginIdentity } = resource;

const origin = "https://clashlens.example";
beforeEach(() => {
  resource.requestJson.mockReset();
});

export function signedInResource(
  loader: (args: never) => Promise<{ data: unknown; init: { status?: number } | null }>,
  name: "bases" | "armies",
) {
  beforeEach(() => {
    vi.stubEnv("CLASHLENS_DASHBOARD_ENABLED", "true");
    resource.getWebsiteConfig.mockReturnValue(loginConfig(origin));
    resource.readLoginIdentity.mockResolvedValue({
      provider: "google",
      providerSubject: "11223344556677889900",
    });
  });
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  return async (query: string) => {
    const request = new Request(`${origin}/resources/players/%232PP/${name}?${query}`);
    try {
      const result = await loader({
        request,
        params: { tag: "#2PP" },
        context: {},
      } as never);
      return { status: result.init?.status ?? 200, data: result.data };
    } catch (thrown) {
      return { status: (thrown as { init: { status: number } }).init.status, data: null };
    }
  };
}
