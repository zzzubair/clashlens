import { Link } from "react-router";
import type { TrackedPlayerEntry } from "../lib/contracts";
import { TrophyIcon } from "./GameIcons";

/** Rankings' rows a page, 50 on every width: short enough to read through
 *  without folding, with one pager at its foot. Links to a rank's page use it. */
export const RANKINGS_PAGE_SIZE = 50;

const RANKINGS_VIEWS = [
  ["live", "Live", "/leaderboards/tracked?view=live&page=1"],
  ["daily", "At Reset", "/leaderboards/tracked?view=daily&page=1"],
  ["finals", "Finals", "/leaderboards/tracked/finals"],
] as const;

/** Rankings' own switch between its boards. */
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
