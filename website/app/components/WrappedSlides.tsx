import { useSyncExternalStore, type CSSProperties, type ReactNode } from "react";

import { seasonDates } from "../lib/season-end";
import {
  afterMidnightShare,
  beatsLine,
  busiestHour,
  hourLabel,
  knownStars,
  localHours,
  percent,
  recorded,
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

export const SLIDE_TITLES: Record<SlideKey, string> = {
  opening: "Your Season",
  arc: "Your Season's arc",
  finish: "Where you landed",
  offense: "On the attack",
  defense: "Holding the line",
  army: "Signature army",
  clock: "Your danger hour",
  persona: "Your Legend Persona",
};

const chars = (words: string, least: number) =>
  ({ "--chars": Math.max(least, Array.from(words).length) }) as CSSProperties;

function Beat({
  setup,
  big,
  bigLabel,
  after,
  children,
}: {
  setup: ReactNode;
  big: string;
  bigLabel?: ReactNode;
  after?: ReactNode;
  children?: ReactNode;
}) {
  const number = /\d|—/.test(big);
  return (
    <>
      <p className="wr-setup wr-step-1">{setup}</p>
      <p
        className={`wr-big wr-step-2${number ? "" : " wr-big-words"}`}
        style={chars(
          number ? big : (big.split(" ").sort((a, b) => b.length - a.length)[0] ?? ""),
          4,
        )}
      >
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
  onReplay?: () => void;
}) {
  const { season, league, detail, armies, persona } = story;
  const rhythm = season.rhythm;
  const saved = recorded(season);
  switch (slide) {
    case "opening": {
      const { attackCount, defenseCount } = season.totals;
      const battles =
        attackCount !== null && defenseCount !== null ? attackCount + defenseCount : null;
      return (
        <>
          <p className="wr-setup wr-step-1">Season Wrapped · {seasonDates(season)}</p>
          <p className="wr-month wr-step-1">Your {seasonMonth(season)} Season</p>
          <h1 className="wr-name wr-step-2" style={chars(wrapped.name ?? wrapped.tag, 5)}>
            <bdi>{wrapped.name ?? wrapped.tag}</bdi>
          </h1>
          <p className="wr-who wr-step-2">
            <span>{wrapped.tag}</span>
            {wrapped.clan ? <bdi>{wrapped.clan}</bdi> : null}
          </p>
          <p className="wr-after wr-step-3">
            {rhythm.playedDays} {saved}Legend days
            {battles === null ? "" : `. ${counted(battles)} ${saved}battles`}. Let&apos;s
            relive how your Season unfolded.
          </p>
        </>
      );
    }
    case "arc": {
      const arc = storyArc(season);
      const unranked = season.days.some(
        (day) => day.state !== "outside" && day.resetRank === null,
      );
      const strip = (
        <RhythmStrip
          days={season.days}
          best={rhythm.bestDay?.day ?? null}
          worst={rhythm.worstDay?.day ?? null}
        />
      );
      const days = [
        rhythm.bestDay &&
          `Best ${saved}day ${signed(rhythm.bestDay.netChange)} (Day ${rhythm.bestDay.day})`,
        rhythm.worstDay &&
          `worst ${saved}${signed(rhythm.worstDay.netChange)} (Day ${rhythm.worstDay.day})`,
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
            setup={`Your highest ${unranked ? "recorded " : ""}place on the Clash Lens board came on Day ${arc.day}.`}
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
              ? `Your best ${saved}Legend day was Day ${arc.day}.`
              : `Here is every ${saved}Legend day of your Season.`
          }
          big={arc.kind === "best-day" ? signed(arc.netChange) : counted(arc.playedDays)}
          bigLabel={
            arc.kind === "best-day" ? "trophies in one day" : `${saved}Legend days played`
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
              #{counted(season.trackedFinalRank)} on Clash Lens&apos;s last Daily board.
            </p>
          ) : null}
        </Beat>
      );
    case "offense": {
      const threes = season.attackStars[3]!;
      const known = knownStars(season.attackStars);
      const perfect = rhythm.perfectDays.length;
      return (
        <Beat
          setup={
            season.totals.attackCount === known
              ? `Across ${counted(known)} ${saved}attacks, you landed…`
              : `Across ${counted(known)} attacks with known stars, you landed…`
          }
          big={counted(threes)}
          bigLabel="three-star attacks"
          after={[
            `${percent(threes / known)} of ${counted(known)} attacks with known stars`,
            beatsLine(league.offense, "offense"),
            perfect
              ? `Including ${perfect} ${saved}perfect +320 ${perfect === 1 ? "day" : "days"}!`
              : null,
          ]
            .filter(Boolean)
            .join(" · ")}
        >
          <StarSplit stars={season.attackStars} label="Your attacks with known stars" />
        </Beat>
      );
    }
    case "defense": {
      const held = league.held?.yours;
      const loss = league.defense?.yours;
      const known = knownStars(season.defenseStars);
      const best = rhythm.bestDefenseDay;
      return (
        <Beat
          setup="When Legend I came knocking…"
          big={held != null ? percent(held) : `−${perDefense(loss!)}`}
          bigLabel={
            held != null
              ? "of defenses held from three stars"
              : `trophies a ${saved}defense`
          }
          after={[
            known ? `${counted(known)} defenses with known stars` : null,
            held != null && loss != null
              ? `${perDefense(loss)} trophies lost a ${saved}defense`
              : null,
            beatsLine(league.defense, "defense"),
          ]
            .filter(Boolean)
            .join(" · ")}
        >
          <StarSplit stars={season.defenseStars} label="Your defenses with known stars" />
          {best ? (
            <p className="wr-note">
              Best {saved}brick-wall day: only {counted(best.trophiesLost)} lost in 8
              defenses on Day {best.day}.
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
          big={top.name}
          bigLabel="your most used army type"
          after={[
            `${percent(top.share)} of ${counted(armies!.offenseAttacks)} attacks with a known army`,
            `${percent(top.threeStarRate)} three stars` +
              (top.leagueThreeStarRate === null
                ? ""
                : ` vs ${percent(top.leagueThreeStarRate)} for ${top.name} in the Top 10,000`),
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
          {top.variant ? (
            <p className="wr-note">
              Variant used most: {top.variant.name}, {counted(top.variant.attacks)} of{" "}
              {counted(top.attacks)} {top.name} {top.attacks === 1 ? "attack" : "attacks"}
              .
            </p>
          ) : null}
          {armies!.toughestDefense ? (
            <p className="wr-note">
              Toughest on your defense: {armies!.toughestDefense.name},{" "}
              {counted(armies!.toughestDefense.trophiesLost)} trophies in{" "}
              {counted(armies!.toughestDefense.defenses)}{" "}
              {armies!.toughestDefense.defenses === 1 ? "defense" : "defenses"} with a
              known army.
            </p>
          ) : null}
        </Beat>
      );
    }
    case "clock":
      return <ClockBeat detail={detail!} />;
    case "persona":
      return (
        <>
          <p className="wr-setup wr-step-1">
            Put it all together, and this Season you were…
          </p>
          <p
            className="wr-persona wr-step-2"
            style={chars(
              persona.name.split(" ").sort((a, b) => b.length - a.length)[0] ?? "",
              6,
            )}
          >
            {persona.name}
          </p>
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

const zoneNeverChanges = () => () => {};

function ClockBeat({ detail }: { detail: NonNullable<WrappedStory["detail"]> }) {
  const zone = useSyncExternalStore(
    zoneNeverChanges,
    () => Intl.DateTimeFormat().resolvedOptions().timeZone,
    () => "UTC",
  );
  const hours = localHours(detail.attackTimes, zone);
  const busiest = busiestHour(hours);
  return (
    <Beat
      setup="Your danger hour…"
      big={busiest === null ? "—" : hourLabel(busiest)}
      bigLabel={`busiest hour, ${zone === "UTC" ? "UTC" : "your time"}`}
      after={`Of ${counted(detail.attackCount)} attacks with a saved time, ${percent(
        afterMidnightShare(hours),
      )} came after midnight and ${percent(
        detail.lateAttacks / detail.attackCount,
      )} in the last ${detail.lateHours} hours before Reset.`}
    >
      <HourBars hours={hours} busiest={busiest} />
    </Beat>
  );
}
