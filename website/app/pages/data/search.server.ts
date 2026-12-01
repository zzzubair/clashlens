import {
  data,
  redirect,
  type UNSAFE_DataWithResponseInit as DataWithResponseInit,
  type LoaderFunctionArgs,
} from "react-router";
import { searchPlayers } from "../../services/players.server";
import type { SearchResponse, WebsiteErrorResponse } from "../../lib/contracts";
import { canonicalPlayerPath, searchedPlayerTag } from "../../lib/player-tag";
import { MAX_SEARCH_QUERY_LENGTH } from "../../lib/validation";

export interface SearchLoaderData {
  search: SearchResponse | null;
  query: string;
  error: WebsiteErrorResponse | null;
}

/**
 * GET /search?q= — every saved player and Clash Lens profile matching the
 * words. A complete #tag opens that player's page instead; the same characters
 * without the # are offered as a player tag beside the name results.
 */
export async function loader({
  request,
  context,
}: LoaderFunctionArgs): Promise<
  SearchLoaderData | DataWithResponseInit<SearchLoaderData>
> {
  const params = new URL(request.url).searchParams;
  const rawQuery = params.get("q") ?? "";
  const query = rawQuery.trim();
  if (rawQuery.length > MAX_SEARCH_QUERY_LENGTH) {
    return {
      search: null,
      query,
      error: {
        error: {
          code: "invalid_input",
          message: "Check the submitted value and try again.",
        },
      },
    };
  }
  const exactTag = searchedPlayerTag(query);
  if (exactTag) {
    const retry = params.get("recheck") === exactTag ? "?retry=1" : "";
    throw redirect(`${canonicalPlayerPath(exactTag)}${retry}`);
  }
  if (query === "") return { search: null, query, error: null };
  const { clientAddressContext } = await import("../../server/client-address.server");
  const { allowSearch, visitorRefusal } = await import("../../server/abuse.server");
  // Both search addresses share one allowance, checked before any backend search.
  const refusal = visitorRefusal(context?.get(clientAddressContext), allowSearch);
  if (refusal) {
    return data(
      { search: null, query, error: await safeError(refusal) },
      { status: refusal.status },
    );
  }
  try {
    return {
      search: await searchPlayers(query),
      query,
      error: null,
    };
  } catch (cause) {
    return { search: null, query, error: await safeError(cause) };
  }
}

async function safeError(cause: unknown): Promise<WebsiteErrorResponse> {
  const { safeWebsiteError } = await import("../../server/errors.server");
  return safeWebsiteError(cause);
}
