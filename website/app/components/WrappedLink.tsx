import { Link } from "react-router";

import type { SummarizedSeasonRef } from "../lib/contracts";
import { seasonDates } from "../lib/season-end";
import { wrappedEntry, wrappedPath } from "../lib/wrapped";
import "../wrapped-link.css";

const RECENT_MS = 28 * 86_400_000;

export function WrappedLink({
  tag,
  seasons,
  selectedSeason,
  nowMs,
}: {
  tag: string;
  seasons: SummarizedSeasonRef[];
  selectedSeason: string | null;
  nowMs: number;
}) {
  const shown =
    selectedSeason === null
      ? seasons
      : seasons.filter((season) => season.seasonId === selectedSeason);
  const season = wrappedEntry(shown, nowMs);
  if (
    season === null ||
    (selectedSeason === null && Date.parse(season.seasonEnd!) < nowMs - RECENT_MS)
  )
    return null;
  return (
    <Link className="wrapped-link lk-sign" to={wrappedPath(tag, season.seasonId)}>
      <span className="wrapped-link-title">Season Wrapped</span>
      <span className="wrapped-link-dates">{seasonDates(season)}</span>
      <span aria-hidden="true" className="wrapped-link-arrow">
        →
      </span>
    </Link>
  );
}
