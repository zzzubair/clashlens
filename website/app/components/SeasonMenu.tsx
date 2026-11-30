import { Form, useLocation, useNavigate } from "react-router";
import type { SummarizedSeasonRef } from "../lib/contracts";
import { seasonDates } from "../lib/season-end";
import { canonicalPlayerPath } from "../lib/player-tag";

// A player's Season menu: This Season, then each past Season with Clash Lens
// days named by its dates, in the same bold style as the Analytics filters.
export function SeasonMenu({
  tag,
  seasons,
  selectedSeason,
  currentAvailable = true,
}: {
  tag: string;
  seasons: SummarizedSeasonRef[];
  selectedSeason: string | null;
  currentAvailable?: boolean;
}) {
  const navigate = useNavigate();
  const location = useLocation();
  const path = canonicalPlayerPath(tag);
  // Older finishes without Clash Lens days are in the separate Older history table.
  // Newest first by the dates each Season is named by: the list arrives oldest
  // first, and out of order where a Season's saved start is missing.
  const past = seasons
    .filter((season) => season.source === "tracked_summary")
    .map(({ seasonId, seasonStart, seasonEnd }) => ({
      seasonId,
      seasonStart,
      seasonEnd,
    }))
    .sort((a, b) => startTime(b) - startTime(a));
  // A selected past Season always keeps its way back, even if the list failed.
  if (
    selectedSeason !== null &&
    !past.some((season) => season.seasonId === selectedSeason)
  )
    past.push({ seasonId: selectedSeason, seasonStart: null, seasonEnd: null });
  if (past.length === 0 && !currentAvailable) return null;
  return (
    <Form method="get" action={path} className="season-menu">
      <label className="filter-field">
        <span className="sr-only">Season</span>
        <select
          name="season"
          value={selectedSeason ?? ""}
          onChange={(event) => {
            const season = event.currentTarget.value;
            void navigate(
              season ? `${path}?season=${encodeURIComponent(season)}` : path,
              {
                state: location.state,
                replace: true,
              },
            );
          }}
        >
          {currentAvailable || selectedSeason !== null ? (
            <option value="">This Season</option>
          ) : (
            <option value="" disabled>
              Choose a Season
            </option>
          )}
          {past.map((season) => (
            <option key={season.seasonId} value={season.seasonId}>
              {seasonDates(season)}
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

// A Season's start for ordering; one without dates sorts last.
function startTime({ seasonStart }: { seasonStart: string | null }) {
  return seasonStart === null ? Number.NEGATIVE_INFINITY : Date.parse(seasonStart);
}
