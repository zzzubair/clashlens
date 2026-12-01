import { useEffect, useState, type ReactNode } from "react";

import { seasonDates } from "../lib/season-end";
import {
  afterMidnightShare,
  beatsLine,
  busiestHour,
  hourLabel,
  localHours,
  percent,
  seasonMonth,
  signed,
  storyArc,
  type SlideKey,
  type Wrapped,
  type WrappedStory,
} from "../lib/wrapped";
import { HourBars, Histogram, RhythmStrip, StarSplit } from "./WrappedCharts";
import { WrappedPoster } from "./WrappedPoster";

const counted = (value: number) => value.toLocaleString("en-US");
const trophies = (value: number) => counted(Math.round(value));
const perDefense = (value: number) => value.toFixed(1);

/** Each slide's name, for the progress bar and the All numbers headings. */
export const SLIDE_TITLES: Record<SlideKey, string> = {
  opening: "Your Season",
  arc: "Your Season's arc",
  finish: "Where you landed",
  offense: "On the attack",
  defense: "Holding the line",
  army: "Signature army",
  clock: "Your danger hour",
  scalp: "Biggest scalp",
  persona: "Your Legend Persona",
};

/**
 * One beat of the story: a setup line, then the big number, then what it
 * means and a picture. The deck reveals the three in turn.
 */
function Beat({
  setup,
  big,
  bigLabel,
  after,
  children,
}: {
  setup: ReactNode;
  big: ReactNode;
  bigLabel?: ReactNode;
  after?: ReactNode;
  children?: ReactNode;
}) {
  // Names and other words take a size down from numbers so they fit.
  const long = typeof big !== "string" || big.length > 8;
  return (
    <>
      <p className="wr-setup wr-step-1">{setup}</p>
      <p className={`wr-big wr-step-2${long ? " wr-big-long" : ""}`}>
        {big}
        {bigLabel ? <span className="wr-big-label">{bigLabel}</span> : null}
      </p>
      {after ? <p className="wr-after wr-step-3">{after}</p> : null}
      {children ? <div className="wr-visual wr-step-3">{children}</div> : null}
    </>
  );
}

export function SlideContent({
  slide,
  wrapped,
  story,
  onReplay,
}: {
  slide: SlideKey;
  wrapped: Wrapped;
  story: WrappedStory;
  /** Starts the story again; absent in the All numbers view. */
  onReplay?: () => void;
}) {
  const { season, league, detail, armies, persona } = story;
  const rhythm = season.rhythm;
  switch (slide) {
    case "opening": {
      const { attackCount, defenseCount } = season.totals;
      const battles =
        attackCount !== null && defenseCount !== null ? attackCount + defenseCount : null;
      return (
        <>
          <p className="wr-setup wr-step-1">Season Wrapped · {seasonDates(season)}</p>
          <p className="wr-month wr-step-1">Your {seasonMonth(season)} Season</p>
          <h1 className="wr-name wr-step-2">
            <bdi>{wrapped.name ?? wrapped.tag}</bdi>
          </h1>
          <p className="wr-who wr-step-2">
            <span className="wr-pill">{wrapped.tag}</span>
            {wrapped.clan ? <bdi className="wr-pill">{wrapped.clan}</bdi> : null}
          </p>
          <p className="wr-after wr-step-3">
            {rhythm.playedDays} Legend days
            {battles === null ? "" : `. ${counted(battles)} battles`}. Let&apos;s relive
            how your Season unfolded.
          </p>
        </>
      );
    }
    case "arc": {
      const arc = storyArc(season);
      const strip = (
        <RhythmStrip
          days={season.days}
          best={rhythm.bestDay?.day ?? null}
          worst={rhythm.worstDay?.day ?? null}
        />
      );
      const days = [
        rhythm.bestDay &&
          `Best day ${signed(rhythm.bestDay.netChange)} (Day ${rhythm.bestDay.day})`,
        rhythm.worstDay &&
          `worst ${signed(rhythm.worstDay.netChange)} (Day ${rhythm.worstDay.day})`,
        rhythm.longestPositiveStreak > 1 &&
          `${rhythm.longestPositiveStreak} gaining days in a row`,
      ]
        .filter(Boolean)
        .join(" · ");
      if (arc.kind === "comeback")
        return (
          <Beat
            setup={`On the Clash Lens board you fell to #${counted(arc.lowRank)} on Day ${arc.lowDay}…`}
            big={`+${counted(arc.climbed)}`}
            bigLabel="places climbed"
            after={`…and stormed back to #${counted(arc.finalRank)} by the final Reset.`}
          >
            {strip}
            {days ? <p className="wr-note">{days}</p> : null}
          </Beat>
        );
      if (arc.kind === "peak")
        return (
          <Beat
            setup={`Your highest place on the Clash Lens board came on Day ${arc.day}.`}
            big={`#${counted(arc.rank)}`}
            bigLabel="at its best"
            after={days || null}
          >
            {strip}
          </Beat>
        );
      return (
        <Beat
          setup={
            arc.kind === "best-day"
              ? `Your best Legend day was Day ${arc.day}.`
              : "Here is every Legend day of your Season."
          }
          big={arc.kind === "best-day" ? signed(arc.netChange) : arc.playedDays}
          bigLabel={
            arc.kind === "best-day" ? "trophies in one day" : "Legend days played"
          }
          after={days || null}
        >
          {strip}
        </Beat>
      );
    }
    case "finish":
      return (
        <Beat
          setup="When the final Reset hit…"
          big={`#${counted(season.officialFinalRank)}`}
          bigLabel="official final rank"
          after={[
            season.finalTrophies === null
              ? null
              : `${counted(season.finalTrophies)} trophies`,
            beatsLine(league.finalTrophies, "trophies"),
          ]
            .filter(Boolean)
            .join(" · ")}
        >
          {league.finalTrophies ? (
            <Histogram
              figure={league.finalTrophies}
              format={trophies}
              label="Final trophies"
              beats={beatsLine(league.finalTrophies, "trophies")}
            />
          ) : null}
          {season.trackedFinalRank !== null ? (
            <p className="wr-note">
              #{counted(season.trackedFinalRank)} on Clash Lens&apos;s last Daily board,
              among tracked players.
            </p>
          ) : null}
        </Beat>
      );
    case "offense": {
      const threes = season.attackStars[3];
      const rate = league.offense?.yours;
      const perfect = rhythm.perfectDays.length;
      return (
        <Beat
          setup={
            season.totals.attackCount !== null
              ? `Across ${counted(season.totals.attackCount)} attacks, you landed…`
              : "On the attack, you landed…"
          }
          big={threes != null ? counted(threes) : percent(rate!)}
          bigLabel={threes != null ? "three-star attacks" : "three-star rate"}
          after={[
            threes != null && rate != null ? `${percent(rate)} three-star rate` : null,
            beatsLine(league.offense, "offense"),
            perfect
              ? `Including ${perfect} perfect +320 ${perfect === 1 ? "day" : "days"}!`
              : null,
          ]
            .filter(Boolean)
            .join(" · ")}
        >
          <StarSplit stars={season.attackStars} label="Your attacks" />
        </Beat>
      );
    }
    case "defense": {
      const held = league.held?.yours;
      const loss = league.defense?.yours;
      const best = rhythm.bestDefenseDay;
      return (
        <Beat
          setup="When Legend I came knocking…"
          big={held != null ? percent(held) : `−${perDefense(loss!)}`}
          bigLabel={
            held != null ? "of defenses held from three stars" : "trophies a defense"
          }
          after={[
            held != null && loss != null
              ? `${perDefense(loss)} trophies lost a defense`
              : null,
            beatsLine(league.defense, "defense"),
          ]
            .filter(Boolean)
            .join(" · ")}
        >
          <StarSplit stars={season.defenseStars} label="Stars attackers took" />
          {best ? (
            <p className="wr-note">
              Best brick-wall day: only {counted(best.trophiesLost)} lost in 8 defenses on
              Day {best.day}.
            </p>
          ) : null}
        </Beat>
      );
    }
    case "army": {
      const top = armies!.offense[0]!;
      return (
        <Beat
          setup="When it mattered, you reached for…"
          big={top.variant?.name ?? top.name}
          after={[
            `${percent(top.share)} of ${counted(armies!.offenseAttacks)} attacks with a known army`,
            `${percent(top.threeStarRate)} three stars` +
              (top.leagueThreeStarRate === null
                ? ""
                : ` vs ${percent(top.leagueThreeStarRate)} Legend average`),
          ].join(" · ")}
        >
          {armies!.offense.length > 1 ? (
            <ol className="wr-armies">
              {armies!.offense.map((army) => (
                <li key={army.typeId}>
                  <span className="wr-army-name">{army.name}</span>
                  <span className="wr-army-share">
                    <span style={{ width: `${Math.round(army.share * 100)}%` }} />
                  </span>
                  <span className="wr-army-rate">{percent(army.share)}</span>
                </li>
              ))}
            </ol>
          ) : null}
          {armies!.toughestDefense ? (
            <p className="wr-note">
              Toughest on your defense: {armies!.toughestDefense.name},{" "}
              {counted(armies!.toughestDefense.trophiesLost)} trophies in{" "}
              {counted(armies!.toughestDefense.defenses)}{" "}
              {armies!.toughestDefense.defenses === 1 ? "defense" : "defenses"}.
            </p>
          ) : null}
        </Beat>
      );
    }
    case "clock":
      return <ClockBeat detail={detail!} />;
    case "scalp": {
      const triple = detail!.biggestTriple!;
      return (
        <Beat
          setup="Your biggest scalp of the Season…"
          big={<bdi>{triple.name ?? triple.tag}</bdi>}
          bigLabel={`#${counted(triple.resetRank)} on the Clash Lens board`}
          after={[
            triple.day ? `Tripled on Day ${triple.day}` : "Tripled",
            `${counted(triple.resetTrophies)} trophies at that Reset`,
          ].join(" · ")}
        />
      );
    }
    case "persona":
      return (
        <>
          <p className="wr-setup wr-step-1">
            Put it all together, and this Season you were…
          </p>
          <p className="wr-persona wr-step-2">{persona.name}</p>
          <p className="wr-after wr-step-2">{persona.reason}</p>
          <div className="wr-step-3">
            <WrappedPoster wrapped={wrapped} story={story} onReplay={onReplay} />
            {detail === null ? (
              <p className="wr-note">
                Attack times, armies and opponents are no longer kept for this Season.
              </p>
            ) : null}
          </div>
        </>
      );
  }
}

/** Attack times, in UTC on the server and the viewer's own time once loaded. */
function ClockBeat({ detail }: { detail: NonNullable<WrappedStory["detail"]> }) {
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
    <Beat
      setup="Your danger hour…"
      big={busiest === null ? "—" : hourLabel(busiest)}
      bigLabel={`busiest hour, ${zone}`}
      after={`${percent(afterMidnightShare(hours))} after midnight · ${percent(
        detail.lateAttacks / detail.attackCount,
      )} in the last ${detail.lateHours} hours before Reset`}
    >
      <HourBars hours={hours} busiest={busiest} />
    </Beat>
  );
}
