import { Form, Link, useLoaderData, useLocation, useNavigation } from "react-router";
import type { SearchLoaderData } from "./data/search.server";
import type { SearchResponse } from "../lib/contracts";
import { canonicalPlayerPath, noMatchHint, possiblePlayerTag } from "../lib/player-tag";
import { Notice, num } from "../ui/parts";
import { SuggestField } from "../ui/suggest";
import "./search.css";
import { Sky } from "../ui/sky";

export { loader } from "./data/search.server";

export function meta() {
  return [{ title: "Search · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

type Plain<T> = T extends { data: infer D; init: unknown } ? D : T;

export default function SearchPage() {
  const d = useLoaderData() as Plain<SearchLoaderData>;
  const busy = useNavigation().state !== "idle";
  const search = d.search;
  const tag = search?.exactTag ? null : possiblePlayerTag(d.query);
  const offerTag = tag && !search?.results.some((r) => r.tag === tag) ? tag : null;
  return (
    <main id="main-content" tabIndex={-1} className="sr-page">
      <Sky className="sr-top">
        <div className="wrap sr-head">
          <h1 className="t-display">Find a player</h1>
          <Form method="get" action="/search" role="search" className="sr-form">
            <label htmlFor="sr-q" className="sr">
              Name, #tag or @username
            </label>
            <SuggestField
              key={d.query}
              id="sr-q"
              defaultValue={d.query}
              placeholder="Name, #tag or @username"
              autoFocus={!d.query}
            />
            <button className="btn" type="submit" disabled={busy}>
              {busy ? "Finding…" : "Find"}
            </button>
          </Form>
        </div>
      </Sky>
      <div className="wrap sr-body" aria-live="polite" aria-busy={busy}>
        {d.error ? <Notice tone="bad">{d.error.error.message}</Notice> : null}
        {offerTag ? (
          <section className="sr-group">
            <h2 className="t-label">Player tag</h2>
            <a className="sr-hit" href={canonicalPlayerPath(offerTag)}>
              <span className="sr-name">Open {offerTag}</span>
            </a>
          </section>
        ) : null}
        {search ? <Results search={search} /> : null}
        {!d.query && !d.error ? (
          <p className="lede sr-hint">
            Any Legend player by name or #tag, or a Clash Lens profile by @username.
          </p>
        ) : null}
      </div>
    </main>
  );
}

function Results({ search }: { search: SearchResponse }) {
  const location = useLocation();
  const back = {
    back: { to: `${location.pathname}${location.search}`, label: "Search" },
  };
  const exact = search.exactTag
    ? search.results.find((r) => r.tag === search.exactTag)
    : null;
  if (search.exactTag && !exact)
    return (
      <section className="empty">
        <p className="t-title">{search.exactTag} has no saved profile yet.</p>
        <a className="btn btn-sky" href={canonicalPlayerPath(search.exactTag)}>
          Open player page
        </a>
      </section>
    );
  if (!search.results.length && !search.users.length)
    return (
      <section className="empty">
        <p className="t-title">Nobody matches “{search.query}”.</p>
        <p className="lede">{noMatchHint(search.query)}</p>
      </section>
    );
  const players = exact ? [exact] : search.results;
  return (
    <div className="search-results">
      {search.users.length ? (
        <section className="sr-group" aria-labelledby="sr-users">
          <h2 id="sr-users" className="t-label">
            Clash Lens profiles
          </h2>
          <ul>
            {search.users.map((u) => (
              <li key={u.username}>
                <Link className="sr-hit" to={`/users/${encodeURIComponent(u.username)}`}>
                  <span className="sr-who">
                    <bdi className="sr-name">{u.displayName}</bdi>
                    <span className="t-small">@{u.username}</span>
                  </span>
                  <span className="sr-side t-small">
                    {u.linkedPlayerCount}{" "}
                    {u.linkedPlayerCount === 1 ? "account" : "accounts"}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {players.length ? (
        <section className="sr-group" aria-labelledby="sr-players">
          <h2 id="sr-players" className="t-label">
            {num(players.length)} {players.length === 1 ? "player" : "players"}
          </h2>
          <ul>
            {players.map((r) => (
              <li key={r.tag}>
                <Link
                  className="sr-hit"
                  to={canonicalPlayerPath(r.tag)}
                  state={back}
                  prefetch="intent"
                >
                  <span className="sr-who">
                    <bdi className="sr-name">{r.name}</bdi>
                    <span className="t-small">
                      {r.tag}
                      {r.clan ? (
                        <>
                          {" · "}
                          <bdi>{r.clan}</bdi>
                        </>
                      ) : null}
                    </span>
                  </span>
                  <span className="sr-side t-num">
                    {r.trophies === null ? (
                      <span className="t-small">Season reset pending</span>
                    ) : (
                      num(r.trophies)
                    )}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
