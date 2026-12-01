import type { SearchResponse, WebsiteErrorResponse } from "./contracts";

export interface PlayerSearchLoaderData {
  query: string;
  search: SearchResponse | null;
  error: WebsiteErrorResponse | null;
}

export const SEARCH_TIMEOUT_MS = 10_000;

/**
 * Asks for suggestions for `query`. A failed or slower than
 * `SEARCH_TIMEOUT_MS` request, or any reply that is not the search endpoint's
 * own, answers as Search unavailable; one cancelled through `signal` answers
 * null.
 */
export async function loadPlayerSuggestions(
  query: string,
  signal: AbortSignal,
  timeoutMs = SEARCH_TIMEOUT_MS,
): Promise<PlayerSearchLoaderData | null> {
  const controller = new AbortController();
  const cancel = () => controller.abort();
  signal.addEventListener("abort", cancel);
  const timeout = setTimeout(cancel, timeoutMs);
  try {
    const response = await fetch(
      `/resources/players/search?q=${encodeURIComponent(query)}`,
      { headers: { Accept: "application/json" }, signal: controller.signal },
    );
    const answer: unknown = await response.json();
    // A proxy in front of the website can answer with its own JSON error.
    // Only the search endpoint's own replies, its refusals included, count.
    if (!isSearchAnswer(answer)) throw new Error("Not a search reply");
    return answer;
  } catch {
    if (signal.aborted) return null;
    return {
      query,
      search: null,
      error: { error: { code: "unavailable", message: "Search did not answer." } },
    };
  } finally {
    clearTimeout(timeout);
    signal.removeEventListener("abort", cancel);
  }
}

function isSearchAnswer(value: unknown): value is PlayerSearchLoaderData {
  if (typeof value !== "object" || value === null) return false;
  const { query, search, error } = value as Record<string, unknown>;
  const found = search as Partial<SearchResponse> | null;
  const failed = error as { error?: { message?: unknown } } | null;
  return (
    typeof query === "string" &&
    (found === null ||
      (typeof found === "object" &&
        typeof found.query === "string" &&
        Array.isArray(found.results) &&
        Array.isArray(found.users))) &&
    (failed === null ||
      (typeof failed === "object" && typeof failed.error?.message === "string"))
  );
}
