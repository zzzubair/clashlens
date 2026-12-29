import { useRef, type ReactNode, type RefObject } from "react";
import { Form, Link, useNavigation } from "react-router";
import type { TrackedPlayerEntry } from "../lib/contracts";
import { formatCount } from "../lib/number-format";
import { MAX_SEARCH_QUERY_LENGTH } from "../lib/validation";
import { moveFocusWithArrows } from "./ArrowKeys";
import { TrophyIcon } from "./GameIcons";
import { SearchIcon } from "./PlayerSearch";

/** Rankings' rows a page, 50 on every width: short enough to read through
 *  without folding, with one pager at its foot. Links to a rank's page use it. */
export const RANKINGS_PAGE_SIZE = 50;

const RANKINGS_VIEWS = [
  ["live", "Live", "/leaderboards/tracked?view=live&page=1"],
  ["daily", "At Reset", "/leaderboards/tracked?view=daily&page=1"],
  ["finals", "End of Season", "/leaderboards/tracked/finals"],
] as const;

export function RankingsViews({ view }: { view: (typeof RANKINGS_VIEWS)[number][0] }) {
  return (
    <nav aria-label="Leaderboard views" className="leaderboard-view-switch">
      {RANKINGS_VIEWS.map(([id, label, to]) => (
        <Link
          key={id}
          className="button secondary"
          aria-current={view === id ? "page" : undefined}
          to={to}
        >
          {label}
        </Link>
      ))}
    </nav>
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
      onKeyDown={(event) =>
        moveFocusWithArrows(event, ".rank-search-results a", input.current)
      }
    >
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
            {searching ? "Searching…" : "Search"}
          </button>
        </div>
      </Form>
      {search ? (
        <div aria-live="polite" aria-busy={searching}>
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
