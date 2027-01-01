import type { LinkedPlayerCard } from "../lib/account-contracts";
import type { ClockBattle, MilestoneOdd, PlayerDay, RankRange } from "../lib/dashboard";
import { CardHead, InfoTip } from "./DashboardParts";
import { updatedAgo } from "../lib/age-format";
import { ShieldIcon, Stars, SwordIcon } from "./GameIcons";
import { TrophyMark } from "./LeaderboardShared";
import { signedNumber as signed } from "../lib/number-format";
import { resetCountdown } from "../lib/clock-format";

const SLOTS = 8;

function rankText(rank: number | null): string {
  return rank === null ? "–" : `#${rank.toLocaleString("en-US")}`;
}

function BattleRow({
  battles,
  count,
  total,
  noun,
  kind,
}: {
  battles: ClockBattle[];
  count: number | null;
  total: number | null;
  noun: string;
  kind: "attack" | "defense";
}) {
  const shown = `${count ?? "–"} of ${SLOTS} ${noun}s`;
  return (
    <div className={`legend-day-battles legend-day-${kind}s`}>
      <div className="legend-day-battles-head">
        {kind === "attack" ? <SwordIcon /> : <ShieldIcon />}
        <span className="legend-day-battles-name">
          {kind === "attack" ? "Attacks" : "Defenses"}
        </span>
        <span className="legend-day-battles-count" aria-hidden="true">
          {count ?? "–"}/{SLOTS}
        </span>
        {total !== null && count ? (
          <b className={total > 0 ? "positive" : total < 0 ? "negative" : ""}>
            {signed(total)}
          </b>
        ) : null}
      </div>
      <ol className="dash-star-boxes" aria-label={shown}>
        {Array.from({ length: SLOTS }, (_, index) => {
          const battle = battles[index];
          if (!battle)
            return <li key={index} className="dash-star-box dash-star-box-empty" />;
          return (
            <li
              key={index}
              className={`dash-star-box dash-star-box-${kind}`}
              aria-label={`${battle.stars} stars, ${signed(battle.trophyChange)} trophies`}
            >
              <Stars count={battle.stars} />
              <b>{signed(battle.trophyChange)}</b>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/** When the card's numbers were read: the older of the day and the board behind the range. */
export function dayReadAt(
  day: PlayerDay | null,
  rangeAtMs: number | null,
): number | null {
  const times = [day?.observedAtMs ?? null, rangeAtMs].filter(
    (at): at is number => at !== null,
  );
  return times.length ? Math.min(...times) : null;
}

export function LegendDayCard({
  player,
  day,
  range,
  rangeAtMs = null,
  projected = null,
  likelyRange = null,
  milestoneOdds = null,
  nowMs = null,
}: {
  player: LinkedPlayerCard;
  day: PlayerDay | null;
  range: RankRange | null;
  rangeAtMs?: number | null;
  projected?: number | null;
  likelyRange?: RankRange | null;
  milestoneOdds?: MilestoneOdd[] | null;
  nowMs?: number | null;
}) {
  const shownRange = likelyRange ?? range;
  const shownOdds = projected && milestoneOdds ? milestoneOdds.slice(0, 2) : [];
  const battles = [...(day?.battles ?? [])].sort((a, b) => a.at - b.at);
  const attacks = battles.filter((battle) => battle.kind === "attack");
  const defenses = battles.filter((battle) => battle.kind === "defense");
  const complete = day?.complete === true;
  const attackCount = complete ? attacks.length : (day?.attacks ?? null);
  const defenseCount = complete ? defenses.length : (day?.defenses ?? null);
  const net = day?.net ?? null;
  const trophies = day ? day.trophies : player.trophies;
  const countdown =
    nowMs === null || day === null ? null : resetCountdown(nowMs, day.dayEndMs);
  const fresh = updatedAgo(dayReadAt(day, rangeAtMs), nowMs);
  return (
    <div className="legend-day-card">
      <CardHead
        info={
          projected ? (
            <InfoTip label="What Projected place means">
              <p>
                {likelyRange
                  ? "Projected place estimates your rank at the next Reset from your recent form, today's battles and how players finished over the last 7 days. About 8 in 10 players finish inside their likely range, which narrows as battles finish."
                  : "Projected place estimates your rank at the next Reset from how players in your spot finished over the last 7 days. It can be hundreds of places out while battles are left, and gets closer through the day."}
              </p>
              {likelyRange && range ? (
                <p>
                  Next Reset range: best {rankText(range.best)}, worst{" "}
                  {rankText(range.worst)}.
                </p>
              ) : null}
            </InfoTip>
          ) : null
        }
        meta={
          fresh ? (
            <span className="legend-day-fresh">{fresh.replace(/^u/, "U")}</span>
          ) : null
        }
        icon="cal"
        title={
          <>
            {day?.dayNumber ? `Legend day ${day.dayNumber}` : "Legend day"}
            <span className="sr-only">, {player.name ?? player.tag}</span>
          </>
        }
      />
      <div className="legend-day-numbers">
        <span className="legend-day-score">
          <span className="sr-only">Trophies</span>
          {day ? (
            <img
              className="legend-day-badge"
              src="/images/legend-league.webp"
              alt=""
              width={151}
              height={160}
            />
          ) : (
            <TrophyMark />
          )}
          <strong className="dash-big">
            {trophies === null ? "–" : trophies.toLocaleString("en-US")}
          </strong>
          <span className="sr-only">Net today</span>
          {net === null ? (
            <span className="sr-only">–</span>
          ) : (
            <span
              className={`legend-day-net ${net > 0 ? "positive" : net < 0 ? "negative" : ""}`}
            >
              {signed(net)}
              <span className="legend-day-net-label"> today</span>
            </span>
          )}
        </span>
        {countdown ? (
          <span className="legend-day-countdown">
            <svg viewBox="0 0 36 36" aria-hidden="true">
              <circle cx="18" cy="18" r="15" />
              <circle
                className="legend-day-countdown-left"
                cx="18"
                cy="18"
                r="15"
                pathLength="1440"
                strokeDasharray={`${countdown.left} 1440`}
              />
            </svg>
            <b>{countdown.text}</b> to Reset
          </span>
        ) : null}
      </div>
      {/* Last Reset and Now are seen; the next Reset is a forecast, so it
          is named the projected place, drawn lighter, and its ember diamond
          sits on the line under the three: on the Likely range, or on the
          Next Reset range, every place still possible, until there is one.
          Before a projection the Next Reset range is Next Reset's number. */}
      <div className="legend-day-places">
        <dl className="legend-day-ranks">
          <div>
            <dt>Last Reset</dt>
            <dd>{rankText(day?.lastResetRank ?? null)}</dd>
          </div>
          <div className="legend-day-now">
            <dt>Now</dt>
            <dd>
              <b className="rank-mark">{rankText(player.rank)}</b>
            </dd>
          </div>
          <div className="legend-day-next">
            <dt>
              {projected ? (
                <>
                  <i className="legend-day-diamond" aria-hidden="true" />
                  Projected place
                </>
              ) : (
                "Next Reset"
              )}
            </dt>
            <dd>
              {projected ? (
                <span className="legend-day-projected">
                  {rankText(projected)}
                  <span className="sr-only"> at Reset</span>
                </span>
              ) : range ? (
                <span className="legend-day-range">
                  <span>
                    <small>best </small>
                    {rankText(range.best)}
                  </span>
                  <span className="legend-day-range-dash">–</span>
                  <span>
                    <small>worst </small>
                    {rankText(range.worst)}
                  </span>
                  <span className="sr-only"> estimate</span>
                </span>
              ) : (
                "–"
              )}
            </dd>
          </div>
        </dl>
        {projected && shownRange ? (
          <p className="legend-day-range legend-day-range-line">
            <span className="legend-day-range-name">
              {likelyRange ? "Likely range" : "Next Reset range"}
            </span>
            <span>
              {likelyRange ? null : <small>best </small>}
              {rankText(shownRange.best)}
            </span>
            <span
              className="legend-day-range-bar"
              style={
                {
                  "--at": `${(100 * (projected - shownRange.best)) / Math.max(1, shownRange.worst - shownRange.best)}%`,
                } as React.CSSProperties
              }
              aria-hidden="true"
            />
            <span>
              {likelyRange ? <span className="sr-only">to </span> : <small>worst </small>}
              {rankText(shownRange.worst)}
            </span>
          </p>
        ) : null}
        {shownOdds.length > 0 ? (
          <ul className="legend-day-odds" aria-label="Finish odds">
            {shownOdds.map((odd) => (
              <li key={odd.rank} className="legend-day-odd">
                <span>{odd.label}</span>
                <b>{odd.percent}%</b>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
      <div className="legend-day-slots">
        <BattleRow
          battles={attacks}
          count={attackCount}
          total={complete ? day.gained : null}
          noun="attack"
          kind="attack"
        />
        <BattleRow
          battles={defenses}
          count={defenseCount}
          total={complete ? day.lost : null}
          noun="defense"
          kind="defense"
        />
      </div>
    </div>
  );
}
