import { CARDS } from "../lib/dashboard";
import type { IncomingArmiesData } from "../lib/dashboard-cards";
import { UnitArt } from "./ArmyPortraits";
import { CardHead, CardNote, InfoTip, Name } from "./DashboardParts";

function place(rank: number): string {
  return `#${rank.toLocaleString("en-US")}`;
}

function sourceNote(source: IncomingArmiesData["rankSource"]): string {
  if (source === "live") return "live rank";
  if (source === "reset") return "last Reset rank";
  return "projected place";
}

export function IncomingArmiesCard({ data }: { data: IncomingArmiesData }) {
  const { targetRank, window } = data;
  const nearby = targetRank !== null;
  return (
    <div className="army-card">
      <CardHead
        icon={CARDS["incoming-armies"].icon}
        title={CARDS["incoming-armies"].title}
        info={
          <InfoTip label="How Tomorrow's incoming armies works">
            <p>
              Shows the army share hitting players near your {sourceNote(data.rankSource)}{" "}
              on the newest counted Legend day. Uses plus or minus 100 places in the Top
              200 and plus or minus 200 places below, smoothed lightly toward the Legend
              average. On a Season's last day it shows every place.
            </p>
          </InfoTip>
        }
      />
      {window === null || data.rows.length === 0 ? (
        <CardNote>Not enough counted defense data yet for your rank band.</CardNote>
      ) : (
        <>
          <p className="dash-muted dash-card-sub">
            {nearby
              ? `Around ${place(targetRank)} (places ${place(window.min)} to ${place(window.max)})`
              : "All places: everyone starts at 5,000"}
          </p>
          <div className="army-offense-row army-head" aria-hidden="true">
            <span>Army type</span>
            <span>{nearby && "Near you"}</span>
            <span>Legends</span>
          </div>
          {data.rows.map((army) => (
            <div className="army-offense-row" key={army.typeId}>
              <span className="army-type">
                <UnitArt unitKey={`army-type:${army.typeId}`} />
                <Name>{army.name}</Name>
              </span>
              <b>
                {nearby && (
                  <>
                    <span className="sr-only">Near you </span>
                    {`${army.sharePercent}%`}
                  </>
                )}
              </b>
              <span className={nearby ? "dash-muted" : undefined}>
                <span className="sr-only">Legends </span>
                {`${army.leaguePercent}%`}
              </span>
            </div>
          ))}
        </>
      )}
    </div>
  );
}
