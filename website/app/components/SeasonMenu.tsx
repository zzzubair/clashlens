import { Form, useLocation, useNavigate } from "react-router";
import type { SummarizedSeasonRef } from "../lib/contracts";
import { LAST_OLDER_SEASON_END, seasonDates } from "../lib/season-end";
import { canonicalPlayerPath } from "../lib/player-tag";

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
  // List-only results go in exactly one place: this menu or Older history.
  const past = seasons
    .filter(
      (season) =>
        season.source === "tracked_summary" ||
        (season.officialHistory?.onSeasonList &&
          season.seasonEnd !== null &&
          Date.parse(season.seasonEnd) > LAST_OLDER_SEASON_END),
    )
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

function startTime({ seasonStart }: { seasonStart: string | null }) {
  return seasonStart === null ? Number.NEGATIVE_INFINITY : Date.parse(seasonStart);
}
