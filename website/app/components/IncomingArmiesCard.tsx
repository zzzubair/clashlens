import { CARDS } from "../lib/dashboard";
import type { IncomingArmiesData } from "../lib/dashboard-cards";
import { UnitArt } from "./ArmyPortraits";
import { CardHead, CardNote, InfoTip, Name } from "./DashboardParts";

function rankLabel(rank: number): string {
  return `#${rank.toLocaleString("en-US")}`;
}

function sourceNote(source: IncomingArmiesData["rankSource"]): string {
  if (source === "projected") return "projected place";
  if (source === "live") return "live rank";
  return "last Reset rank";
}

export function IncomingArmiesCard({ data }: { data: IncomingArmiesData }) {
  const empty =
    data.rows.length === 0 || data.targetRank === null || data.window === null
      ? "Not enough counted defense data yet for your rank band."
      : null;
  return (
    <div className="army-card">
      <CardHead
        icon={CARDS["incoming-armies"].icon}
        title="Tomorrow's incoming armies"
        info={
          <InfoTip label="How Tomorrow's incoming armies works">
            <p>
              Shows the army share hitting players near your {sourceNote(data.rankSource)}{" "}
              on the newest counted Legend day. Uses plus or minus 100 places in the Top
              200 and plus or minus 200 places below, smoothed lightly toward the Legend
              average.
            </p>
          </InfoTip>
        }
      />
      {empty || data.targetRank === null || data.window === null ? (
        <CardNote>{empty}</CardNote>
      ) : (
        <>
          <p className="dash-muted dash-card-sub">
            {`Around ${rankLabel(data.targetRank)} (places ${rankLabel(data.window.min)} to ${rankLabel(data.window.max)})`}
          </p>
          <div className="army-offense-row army-head" aria-hidden="true">
            <span>Army type</span>
            <span>Near you</span>
            <span>Legends</span>
          </div>
          {data.rows.map((army) => (
            <div className="army-offense-row" key={army.typeId}>
              <span className="army-type">
                <UnitArt unitKey={`army-type:${army.typeId}`} />
                <Name>{army.name}</Name>
              </span>
              <b>{`${army.sharePercent}%`}</b>
              <span className="dash-muted">{`${army.leaguePercent}%`}</span>
            </div>
          ))}
        </>
      )}
    </div>
  );
}
