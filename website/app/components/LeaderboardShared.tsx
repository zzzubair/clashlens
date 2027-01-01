import { useRef, type ReactNode, type RefObject } from "react";
import { Form, Link, useNavigate, useNavigation } from "react-router";
import type { TrackedPlayerEntry } from "../lib/contracts";
import { formatCount } from "../lib/number-format";
import { seasonDates } from "../lib/season-end";
import type { SeasonFinalsRef } from "../lib/season-finals";
import { MAX_SEARCH_QUERY_LENGTH } from "../lib/validation";
import { moveFocusWithArrows } from "./ArrowKeys";
import type { BackHandle } from "./BackLink";
import { TrophyIcon } from "./GameIcons";
import { SearchIcon } from "./PlayerSearch";

/** Rankings' rows a page, 50 on every width: short enough to read through
 *  without folding, with one pager at its foot. Links to a rank's page use it. */
export const RANKINGS_PAGE_SIZE = 50;

export const FINALS_PATH = "/leaderboards/tracked/finals";
const CURRENT_SEASON = "/leaderboards/tracked?view=live&page=1";

export const backToCurrentSeason: BackHandle = {
  back: { to: CURRENT_SEASON, label: "Current season" },
};

export function RankingsSeasonMenu({
  seasons,
  season = null,
  pastReset,
  typedSearch,
}: {
  seasons: SeasonFinalsRef[];
  season?: SeasonFinalsRef | null;
  pastReset?: string | null;
  typedSearch?: () => string;
}) {
  const navigate = useNavigate();
  const listed =
    season === null || seasons.some(({ seasonId }) => seasonId === season.seasonId)
      ? seasons
      : [season, ...seasons];
  if (listed.length === 0) return null;
  return (
    <Form method="get" action={FINALS_PATH} className="season-menu">
      <label className="filter-field">
        <span className="sr-only">Season</span>
        <select
          name="season"
          value={season?.seasonId ?? (pastReset ? "at-reset" : "")}
          onChange={(event) => {
            const picked = event.currentTarget.value;
            if (!picked) return void navigate(CURRENT_SEASON);
            const query = new URLSearchParams({ season: picked, page: "1" });
            const search = typedSearch?.().trim();
            if (search) query.set("q", search);
            void navigate(`${FINALS_PATH}?${query.toString()}`);
          }}
        >
          {pastReset ? (
            <option value="at-reset" disabled>
              At Reset, {pastReset}
            </option>
          ) : null}
          <option value="">Current season</option>
          {listed.map((one) => (
            <option key={one.seasonId} value={one.seasonId}>
              {seasonDates(one)}
              {one.published ? "" : " (not available)"}
            </option>
          ))}
        </select>
      </label>
      <noscript>
        <button type="submit">Show Season</button>
      </noscript>
    </Form>
  );
}

type SearchMatch = { tag: string; name: string | null; rank: number; trophies: number };

export function LeaderboardSearch({
  title,
  formLabel,
  hidden,
  placeholder,
  query,
  search,
  resultUrl,
  noMatch,
  field,
  menu,
  children,
}: {
  title: string;
  formLabel: string;
  hidden: Record<string, string>;
  placeholder: string;
  query: string;
  search: { hasMore: boolean; results: SearchMatch[] } | null;
  resultUrl: (match: SearchMatch) => string;
  noMatch: ReactNode;
  field?: RefObject<HTMLInputElement | null>;
  menu: ReactNode;
  children: ReactNode;
}) {
  const ownField = useRef<HTMLInputElement>(null);
  const input = field ?? ownField;
  const navigation = useNavigation();
  const searching = navigation.state !== "idle" && !!navigation.formData?.has("q");
  return (
    <section
      className="leaderboard-search"
      aria-label={title}
      data-page-search
      onKeyDown={(event) => {
        if (!(event.target instanceof HTMLSelectElement))
          moveFocusWithArrows(event, ".rank-search-results a", input.current);
      }}
    >
      <div className="rankings-find">
        <Form method="get" role="search" aria-label={formLabel}>
          {Object.entries(hidden).map(([name, value]) => (
            <input key={name} type="hidden" name={name} value={value} />
          ))}
          <label htmlFor="rank-query" className="sr-only">
            {title}
          </label>
          <div className="search-controls rank-search-controls">
            <SearchIcon className="search-field-icon" />
            <input
              ref={input}
              id="rank-query"
              type="search"
              name="q"
              defaultValue={query}
              key={query}
              placeholder={placeholder}
              maxLength={MAX_SEARCH_QUERY_LENGTH}
              autoCapitalize="none"
              autoCorrect="off"
              enterKeyHint="search"
            />
            <button type="submit" disabled={searching}>
              <SearchIcon className="search-go-icon" />
              <span className="search-go-word">
                {searching ? "Searching…" : "Search"}
              </span>
            </button>
          </div>
        </Form>
        {menu}
      </div>
      {children}
      {search ? (
        <div className="rank-search-matches" aria-live="polite" aria-busy={searching}>
          {search.results.length ? null : <p>{noMatch}</p>}
          <ul className="rank-search-results">
            {search.results.map((entry) => (
              <li key={entry.tag}>
                <Link to={resultUrl(entry)}>
                  <span>
                    <strong>
                      <bdi>{entry.name ?? entry.tag}</bdi>
                    </strong>
                    <small>{entry.tag}</small>
                  </span>
                  <span>
                    <strong>Rank {formatCount(entry.rank)}</strong>
                    <small>{formatCount(entry.trophies)} trophies</small>
                  </span>
                </Link>
              </li>
            ))}
          </ul>
          {search.hasMore ? <p>First 20 matches shown.</p> : null}
        </div>
      ) : null}
    </section>
  );
}

/** The game's trophy beside a trophy count, sized by each page's
 *  `.trophy-mark` rules. */
export function TrophyMark() {
  return <TrophyIcon className="trophy-mark" />;
}

export function latestObservation(entries: TrackedPlayerEntry[]) {
  return entries.reduce<string | null>((latest, entry) => {
    if (latest === null) return entry.freshness.observedAt;
    return Date.parse(entry.freshness.observedAt) > Date.parse(latest)
      ? entry.freshness.observedAt
      : latest;
  }, null);
}
