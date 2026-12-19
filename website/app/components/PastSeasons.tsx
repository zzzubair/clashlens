import { Suspense } from "react";
import { Await } from "react-router";

import type { PastSeasonFinish } from "../lib/contracts";
import { LAST_OLDER_SEASON_END, seasonRange } from "../lib/season-end";

const endFormatter = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  timeZone: "UTC",
});
const monthFormatter = new Intl.DateTimeFormat("en-GB", {
  month: "short",
  year: "numeric",
  timeZone: "UTC",
});

export function PastSeasons({
  finishes,
}: {
  finishes: Promise<PastSeasonFinish[] | null> | undefined;
}) {
  if (finishes === undefined) return null;
  return (
    <Suspense fallback={null}>
      <Await resolve={finishes} errorElement={null}>
        {(resolved) => {
          const older = (resolved ?? []).filter(
            (finish) =>
              finish.source === "clashking" ||
              finish.seasonEnd === null ||
              Date.parse(finish.seasonEnd) <= LAST_OLDER_SEASON_END,
          );
          return older.length > 0 ? <PastSeasonList finishes={older} /> : null;
        }}
      </Await>
    </Suspense>
  );
}

export function PastSeasonList({ finishes }: { finishes: PastSeasonFinish[] }) {
  const allOfficial = finishes.every((finish) => finish.source === "game");
  const mixed = !allOfficial && finishes.some((finish) => finish.source === "game");
  const legacy = finishes.some((finish) => finish.source === undefined);
  const recent = finishes.some(
    (finish) => finish.seasonEnd && Date.parse(finish.seasonEnd) > LAST_OLDER_SEASON_END,
  );
  return (
    <section className="data-section past-seasons" aria-labelledby="past-seasons-title">
      <details>
        <summary>
          <h2 id="past-seasons-title">Older history</h2>
          <span>
            {recent
              ? "Includes recent finishes missing from the game"
              : `Seasons that ended up to ${endFormatter.format(LAST_OLDER_SEASON_END).replace("Sept", "Sep")}`}
          </span>
        </summary>
        <p className="section-note" data-sources={legacy ? undefined : ""}>
          {allOfficial ? (
            "Official results from the game."
          ) : (
            <>
              {mixed && "Official results from the game. * "}From{" "}
              <a href="https://clashk.ing" rel="noopener">
                ClashKing
              </a>
              {legacy ? ", or the game's own Season results where it has them." : "."}
            </>
          )}
        </p>
        <div
          className="table-wrap top-space"
          tabIndex={0}
          role="region"
          aria-label="Older history table"
        >
          <table className="data-table" aria-label="Older history">
            <thead>
              <tr>
                <th scope="col">Season</th>
                <th scope="col">Global rank</th>
                <th scope="col">Final trophies</th>
              </tr>
            </thead>
            <tbody>
              {finishes.map((finish) => (
                <tr key={finish.seasonId}>
                  <th scope="row">
                    {pastSeasonLabel(finish)}
                    {mixed && finish.source === "clashking" && (
                      <>
                        <sup aria-hidden="true">*</sup>
                        <span className="sr-only"> From ClashKing</span>
                      </>
                    )}
                  </th>
                  {finish.globalRank === null ? (
                    <td>Not recorded</td>
                  ) : (
                    <td className="past-season-rank">
                      {`#${finish.globalRank.toLocaleString("en-GB")}`}
                    </td>
                  )}
                  <td>{finish.trophies?.toLocaleString("en-GB") ?? "Not recorded"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </section>
  );
}

export function pastSeasonLabel(finish: PastSeasonFinish): string {
  if (finish.seasonStart !== null && finish.seasonEnd !== null) {
    return seasonRange(new Date(finish.seasonStart), new Date(finish.seasonEnd));
  }
  return monthFormatter
    .format(new Date(`${finish.seasonId}-01T00:00:00Z`))
    .replace("Sept", "Sep");
}
