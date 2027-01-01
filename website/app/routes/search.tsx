import {
  data,
  Link,
  redirect,
  useLoaderData,
  useNavigation,
  type UNSAFE_DataWithResponseInit as DataWithResponseInit,
  type LoaderFunctionArgs,
} from "react-router";
import { searchPlayers } from "../services/players.server";

import { useBackState } from "../components/BackLink";
import { ErrorNotice } from "../components/ErrorNotice";
import { PageSearch } from "../components/PageSearch";
import type { SearchResponse, WebsiteErrorResponse } from "../lib/contracts";
import { formatNumber } from "../lib/number-format";
import {
  canonicalPlayerPath,
  noMatchHint,
  possiblePlayerTag,
  searchedPlayerTag,
} from "../lib/player-tag";
import { MAX_SEARCH_QUERY_LENGTH } from "../lib/validation";

export interface SearchLoaderData {
  search: SearchResponse | null;
  query: string;
  error: WebsiteErrorResponse | null;
}

export function meta() {
  return [{ title: "Search · Clash Lens" }];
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
  const { clientAddressContext } = await import("../server/client-address.server");
  const { allowSearch, visitorRefusal } = await import("../server/abuse.server");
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

export function headers() {
  return { "Cache-Control": "no-store" };
}

export default function Search() {
  const data = useLoaderData<typeof loader>();
  const searching = useNavigation().state !== "idle";
  return (
    <main id="main-content" tabIndex={-1} className="page-shell home-page search-page">
      <div className="page-head">
        <h1>Search players</h1>
        <p>Any Legend player by name or #tag, or a Clash Lens profile by @username.</p>
      </div>
      <PageSearch
        query={data.query}
        results={
          <>
            <TagChoice query={data.query} search={data.search} />
            {data.search ? <SearchResults search={data.search} busy={searching} /> : null}
          </>
        }
      />
      {data.error ? <ErrorNotice error={data.error} /> : null}
    </main>
  );
}

function TagChoice({ query, search }: { query: string; search: SearchResponse | null }) {
  const tag = search?.exactTag ? null : possiblePlayerTag(query);
  if (!tag || search?.results.some((result) => result.tag === tag)) return null;
  return (
    <section className="search-results">
      <h3>Player tag</h3>
      <a className="button button-secondary" href={canonicalPlayerPath(tag)}>
        Open {tag}
      </a>
    </section>
  );
}

function SearchResults({ search, busy }: { search: SearchResponse; busy: boolean }) {
  const users = search.users;
  return (
    <div className="search-results" aria-live="polite" aria-busy={busy}>
      {users.length > 0 ? (
        <section aria-labelledby="profile-search-title">
          <h3 id="profile-search-title">Clash Lens profiles</h3>
          <ul className="search-result-list">
            {users.map((user) => (
              <li key={user.username}>
                <div className="search-result search-result-profile">
                  <div>
                    <Link
                      className="player-name"
                      to={`/users/${encodeURIComponent(user.username)}`}
                    >
                      <bdi>{user.displayName}</bdi>{" "}
                      <span className="profile-badge">Clash Lens profile</span>
                    </Link>
                    <span className="player-tag">@{user.username}</span>
                  </div>
                  <span>
                    {user.linkedPlayerCount} linked{" "}
                    {user.linkedPlayerCount === 1 ? "account" : "accounts"}
                  </span>
                </div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {search.results.length > 0 || search.exactTag || users.length === 0 ? (
        <PlayerSearchResults search={search} />
      ) : null}
    </div>
  );
}

function PlayerSearchResults({ search }: { search: SearchResponse }) {
  if (search.exactTag) {
    const result = search.results.find((entry) => entry.tag === search.exactTag);
    return (
      <section>
        <h3>Player tag</h3>
        {result ? (
          <SearchResult result={result} />
        ) : (
          <p>
            We haven't saved a profile for <strong>{search.exactTag}</strong> yet.
          </p>
        )}
        {!result ? (
          <a
            className="button button-secondary"
            href={canonicalPlayerPath(search.exactTag)}
          >
            Open player profile
          </a>
        ) : null}
      </section>
    );
  }
  if (search.results.length === 0) {
    return (
      <section>
        <h3>No players or profiles found</h3>
        <p>{noMatchHint(search.query)}</p>
      </section>
    );
  }
  return (
    <section>
      <h3>Clash of Clans players</h3>
      <ul className="search-result-list">
        {search.results.map((result) => (
          <li key={result.tag}>
            <SearchResult result={result} />
          </li>
        ))}
      </ul>
    </section>
  );
}

function SearchResult({ result }: { result: SearchResponse["results"][number] }) {
  const backState = useBackState("Search");
  return (
    <div className="search-result">
      <div>
        <Link
          className="player-name"
          to={canonicalPlayerPath(result.tag)}
          state={backState}
        >
          <bdi>{result.name}</bdi>
        </Link>
        <span className="player-tag">{result.tag}</span>
      </div>
      <div className="search-context">
        <bdi>{result.clan}</bdi>
        <span>
          {result.trophies === null
            ? "Waiting for this player's Season reset"
            : `${formatNumber(result.trophies)} trophies`}
        </span>
      </div>
    </div>
  );
}

async function safeError(cause: unknown): Promise<WebsiteErrorResponse> {
  const { safeWebsiteError } = await import("../server/errors.server");
  return safeWebsiteError(cause);
}
