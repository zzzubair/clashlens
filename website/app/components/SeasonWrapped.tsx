import { useEffect, useState, type ReactNode } from "react";

import { utcDate } from "../lib/date-format";
import { seasonDates } from "../lib/season-end";
import {
  afterMidnightShare,
  beatsLine,
  busiestHour,
  hourLabel,
  localHours,
  percent,
  signed,
  type Wrapped,
  type WrappedStory,
} from "../lib/wrapped";
import { HourBars, Histogram, RhythmStrip, StarSplit } from "./WrappedCharts";
import { WrappedPoster } from "./WrappedPoster";

const counted = (value: number) => value.toLocaleString("en-US");
const trophies = (value: number) => counted(Math.round(value));
const rate = (value: number) => percent(value);
const perDefense = (value: number) => value.toFixed(1);

function Card({
  id,
  kicker,
  headline,
  line,
  children,
}: {
  id: string;
  kicker: string;
  headline: ReactNode;
  line?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <section className="wr-card" aria-labelledby={`wr-${id}`}>
      <p className="wr-kicker" id={`wr-${id}`}>
        {kicker}
      </p>
      <p className="wr-headline">{headline}</p>
      {line ? <p className="wr-line">{line}</p> : null}
      {children}
    </section>
  );
}

/** The whole Wrapped story for one finished Season, card by card. */
export function SeasonWrapped({
  wrapped,
  story,
}: {
  wrapped: Wrapped;
  story: WrappedStory;
}) {
  const { season, league, detail, armies, persona } = story;
  const rhythm = season.rhythm;
  return (
    <>
      <header className="wr-hero">
        <p className="wr-kicker">Season Wrapped · {seasonDates(season)}</p>
        <h1>
          <bdi>{wrapped.name ?? wrapped.tag}</bdi>
        </h1>
        <p className="wr-who">
          <span>{wrapped.tag}</span>
          {wrapped.clan ? <bdi className="wr-clan">{wrapped.clan}</bdi> : null}
        </p>
        <div className="wr-persona">
          <span className="wr-persona-label">Legend Persona</span>
          <strong>{persona.name}</strong>
          <span>{persona.reason}</span>
        </div>
        <dl className="wr-finals">
          <div>
            <dt>Final trophies</dt>
            <dd>{season.finalTrophies === null ? "—" : counted(season.finalTrophies)}</dd>
          </div>
          <div>
            <dt>Official final rank</dt>
            <dd>#{counted(season.officialFinalRank)}</dd>
          </div>
          <div>
            <dt title="Place on Clash Lens's last Daily board of the Season, among tracked players">
              Clash Lens rank
            </dt>
            <dd>
              {season.trackedFinalRank === null
                ? "—"
                : `#${counted(season.trackedFinalRank)}`}
            </dd>
          </div>
        </dl>
        {season.correctionsOpen ? (
          <p className="wr-note">
            Corrections can still change these until{" "}
            {utcDate(Date.parse(season.seasonEnd) + 8 * 86_400_000)}.
          </p>
        ) : null}
      </header>

      {league.finalTrophies ? (
        <Card
          id="finish"
          kicker="Where you finished"
          headline={beatsLine(league.finalTrophies, "trophies") ?? "Final trophies"}
          line={`Final trophies of ${counted(league.finalTrophies.players)} tracked Legends`}
        >
          <Histogram
            figure={league.finalTrophies}
            format={trophies}
            label="Final trophies"
            beats={beatsLine(league.finalTrophies, "trophies")}
          />
        </Card>
      ) : null}

      <Card
        id="days"
        kicker="Your 28 days"
        headline={`${rhythm.playedDays} Legend days played`}
        line={
          [
            rhythm.bestDay &&
              `Best ${signed(rhythm.bestDay.netChange)} on Day ${rhythm.bestDay.day}`,
            rhythm.worstDay &&
              `worst ${signed(rhythm.worstDay.netChange)} on Day ${rhythm.worstDay.day}`,
            rhythm.longestPositiveStreak > 1 &&
              `${rhythm.longestPositiveStreak} gaining days in a row`,
          ]
            .filter(Boolean)
            .join(" · ") || null
        }
      >
        <RhythmStrip
          days={season.days}
          best={rhythm.bestDay?.day ?? null}
          worst={rhythm.worstDay?.day ?? null}
        />
        <ul className="wr-key" aria-hidden="true">
          <li className="wr-key-up">Gain</li>
          <li className="wr-key-down">Loss</li>
          {rhythm.unplayedDays ? <li className="wr-key-unplayed">No battles</li> : null}
          {rhythm.missingDays ? (
            <li className="wr-key-missing">No saved result</li>
          ) : null}
          {rhythm.outsideDays ? (
            <li className="wr-key-outside">Outside Legend I</li>
          ) : null}
        </ul>
        <dl className="wr-facts">
          {season.totals.attackCount !== null ? (
            <Fact label="Attacks" value={counted(season.totals.attackCount)} />
          ) : null}
          {season.totals.defenseCount !== null ? (
            <Fact label="Defenses" value={counted(season.totals.defenseCount)} />
          ) : null}
          <Fact label="+320 days" value={counted(rhythm.perfectDays.length)} />
          <Fact label="Days with no battles" value={counted(rhythm.unplayedDays)} />
          {rhythm.missingDays ? (
            <Fact label="Days not saved" value={counted(rhythm.missingDays)} />
          ) : null}
        </dl>
      </Card>

      {league.offense?.yours != null ? (
        <Card
          id="offense"
          kicker="Offense"
          headline={`${rate(league.offense.yours)} three-star rate`}
          line={beatsLine(league.offense, "offense")}
        >
          <Histogram
            figure={league.offense}
            format={rate}
            label="Three-star rates"
            beats={beatsLine(league.offense, "offense")}
          />
          <p className="wr-compare">Legend average {rate(league.offense.average)}</p>
          <StarSplit stars={season.attackStars} label="Your attacks" />
        </Card>
      ) : null}

      {league.defense?.yours != null ? (
        <Card
          id="defense"
          kicker="Defense"
          headline={`${perDefense(league.defense.yours)} trophies lost a defense`}
          line={beatsLine(league.defense, "defense")}
        >
          <Histogram
            figure={league.defense}
            format={perDefense}
            label="Trophies lost a defense"
            beats={beatsLine(league.defense, "defense")}
          />
          <p className="wr-compare">
            Legend average {perDefense(league.defense.average)}
            {league.held?.yours != null
              ? ` · Held ${rate(league.held.yours)} from three stars (average ${rate(league.held.average)})`
              : ""}
          </p>
          <StarSplit stars={season.defenseStars} label="Stars attackers took" />
        </Card>
      ) : null}

      {detail && detail.attackCount > 0 ? <HoursCard detail={detail} /> : null}

      {armies && armies.offense.length > 0 ? (
        <Card
          id="armies"
          kicker="Signature army"
          headline={armies.offense[0]!.variant?.name ?? armies.offense[0]!.name}
          line={`${percent(armies.offense[0]!.share)} of ${counted(armies.offenseAttacks)} attacks with a known army`}
        >
          <ol className="wr-armies">
            {armies.offense.map((army) => (
              <li key={army.typeId}>
                <span className="wr-army-name">
                  {army.name}
                  {army.variant ? <small>{army.variant.name}</small> : null}
                </span>
                <span className="wr-army-share">
                  <span style={{ width: `${Math.round(army.share * 100)}%` }} />
                </span>
                <span className="wr-army-rate">
                  {rate(army.threeStarRate)} 3★
                  {army.leagueThreeStarRate !== null ? (
                    <small>avg {rate(army.leagueThreeStarRate)}</small>
                  ) : null}
                </span>
              </li>
            ))}
          </ol>
          {armies.toughestDefense ? (
            <p className="wr-compare">
              Toughest on defense: {armies.toughestDefense.name},{" "}
              {counted(armies.toughestDefense.trophiesLost)} trophies in{" "}
              {counted(armies.toughestDefense.defenses)}{" "}
              {armies.toughestDefense.defenses === 1 ? "defense" : "defenses"}
            </p>
          ) : null}
        </Card>
      ) : null}

      {detail?.biggestTriple || rhythm.bestDefenseDay ? (
        <Card id="moments" kicker="Biggest moments" headline="Highlights">
          <ul className="wr-moments">
            {detail?.biggestTriple ? (
              <li>
                <strong>
                  Tripled #{counted(detail.biggestTriple.resetRank)}{" "}
                  <bdi>{detail.biggestTriple.name ?? detail.biggestTriple.tag}</bdi>
                </strong>
                <span>
                  {counted(detail.biggestTriple.resetTrophies)} trophies at Reset
                  {detail.biggestTriple.day ? `, Day ${detail.biggestTriple.day}` : ""}
                </span>
              </li>
            ) : null}
            {rhythm.bestDefenseDay ? (
              <li>
                <strong>
                  {counted(rhythm.bestDefenseDay.trophiesLost)} lost in 8 defenses
                </strong>
                <span>Best defense day, Day {rhythm.bestDefenseDay.day}</span>
              </li>
            ) : null}
          </ul>
        </Card>
      ) : null}

      {detail === null ? (
        <p className="wr-note wr-retired">
          Attack times, armies and opponents are no longer kept for this Season.
        </p>
      ) : null}

      <WrappedPoster wrapped={wrapped} story={story} />
    </>
  );
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </div>
  );
}

/** Attack times, in UTC on the server and the viewer's own time once loaded. */
function HoursCard({ detail }: { detail: NonNullable<WrappedStory["detail"]> }) {
  const [offset, setOffset] = useState<number | null>(null);
  useEffect(() => setOffset(-new Date().getTimezoneOffset()), []);
  const hours = localHours(detail.attackHoursUtc, offset ?? 0);
  const busiest = busiestHour(hours);
  const zone =
    offset === null || offset === 0
      ? "UTC"
      : `your time (UTC${offset > 0 ? "+" : "−"}${Math.floor(Math.abs(offset) / 60)}${
          Math.abs(offset) % 60
            ? `:${String(Math.abs(offset) % 60).padStart(2, "0")}`
            : ""
        })`;
  return (
    <Card
      id="hours"
      kicker="When you attack"
      headline={
        busiest === null ? "No attack times" : `Busiest hour: ${hourLabel(busiest)}`
      }
      line={`${percent(afterMidnightShare(hours))} after midnight · ${percent(
        detail.lateAttacks / detail.attackCount,
      )} in the last ${detail.lateHours} hours before Reset · ${zone}`}
    >
      <HourBars hours={hours} busiest={busiest} />
    </Card>
  );
}
