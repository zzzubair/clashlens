import { afterEach, beforeEach, vi } from "vitest";

export function usePythonApi() {
  const fetch = vi.fn();
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("NODE_ENV", "test");
    vi.stubEnv("CLASHLENS_PYTHON_API_URL", "http://python-fixture.test/");
    vi.stubEnv("CLASHLENS_PYTHON_HMAC_SECRET_FILE", undefined);
    vi.stubEnv(
      "CLASHLENS_PYTHON_HMAC_SECRET_B64",
      "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
    );
    vi.stubGlobal("fetch", fetch.mockReset());
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });
  return fetch;
}
