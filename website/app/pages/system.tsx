import { data } from "react-router";
import {
  BattleClock,
  PathChart,
  RangeMeter,
  Slots,
  StarTiles,
  type PathPoint,
  type Slot,
} from "../ui/charts";
import { MedalBar, MedalKey, starShares, WinLadder } from "../ui/army-charts";
import { RowArt } from "../ui/army-art";
import { Icon } from "../ui/icons";
import { Delta, IconButton } from "../ui/parts";
import { PixelStar, Podium, RungList, StarRow, TrophyStep } from "../ui/pixel";
import { Ground, Sky } from "../ui/sky";
import type { ArmyRow } from "../lib/army-stats";
import "./system.css";

/** The living design system: every Clash Lens piece, with made-up numbers.
 *  Development and test only; production answers 404. */
export function loader() {
  if (process.env.NODE_ENV === "production") throw data(null, { status: 404 });
  return null;
}

export function meta() {
  return [
    { title: "Design system · Clash Lens" },
    { name: "robots", content: "noindex" },
  ];
}

const ATTACKS: Slot[] = [
  { trophies: 40, stars: 3 },
  { trophies: 40, stars: 3 },
  { trophies: 32, stars: 2 },
  { trophies: 40, stars: 3 },
  { trophies: 16, stars: 1 },
];
const DEFENSES: Slot[] = [
  { trophies: -16, stars: 1 },
  { trophies: 0, stars: 0 },
  { trophies: -40, stars: 3 },
  { trophies: -32, stars: 2 },
];
const LEADERS = [
  { tag: "#A", name: "Tommy", trophies: 5634, change: 217 },
  { tag: "#B", name: "anokt", trophies: 5625, change: 208 },
  { tag: "#C", name: "LOST★stefan", trophies: 5617, change: 217 },
  { tag: "#D", name: "Hang Tuah", trophies: 5596, change: 176 },
  { tag: "#E", name: "Hang JebΔt", trophies: 5512, change: -24 },
  { tag: "#F", name: "theBERKAY", trophies: 5404, change: 104 },
];
const army = (key: string, label: string, usage: number, stars: number[]): ArmyRow => ({
  key,
  label,
  usageCount: 1000,
  usageDenominator: 4000,
  usageRate: usage,
  starCounts: stars as [number, number, number, number],
});
const ARMIES = [
  army("army-type:3", "Thrower", 0.27, [12, 30, 220, 738]),
  army("army-type:4", "Hydra", 0.235, [15, 34, 260, 691]),
  army("army-type:5", "Super Bowler", 0.218, [14, 31, 258, 697]),
];

const REAL = [
  army("army-type:3", "Thrower", 0.2701, [34, 2009, 13492, 43693]),
  army("army-type:4", "Hydra", 0.2349, [4, 916, 14984, 35622]),
  army("army-type:5", "Super Bowler", 0.2183, [4, 796, 13702, 33371]),
  army("army-type:6", "Fireball Super Minion", 0.0738, [0, 329, 5014, 10851]),
  army("army-type:8", "Dragon Rider", 0.0511, [2, 312, 2428, 8463]),
  army("army-type:7", "Super Yeti", 0.0491, [1, 252, 3084, 7427]),
  army("army-type:9", "LaLo", 0.0359, [0, 257, 1848, 5779]),
  army("army-type:10", "Fireball Ruin Witch", 0.0251, [2, 199, 1298, 4000]),
  army("army-type:16", "Thrower + Ruin Witch", 0.0059, [0, 47, 280, 968]),
].map((r) => ({ ...r, usageCount: r.starCounts!.reduce((a, b) => a + b, 0) }));

const COLOURS: Array<[string, string]> = [
  ["--sky", "Sky"],
  ["--sky-3", "Sky, lowest"],
  ["--sky-4", "Horizon"],
  ["--ground", "Ground"],
  ["--grass", "Won, attacks"],
  ["--ruby", "Lost, defenses"],
  ["--gold", "Totals, 3 stars"],
  ["--silver", "2 stars"],
  ["--bronze", "1 star"],
  ["--violet", "Ranks, estimates"],
  ["--you", "You"],
  ["--s1", "Usage"],
];

// Example days for the star tiles: [stars of each attack], [stars against].
const DAYS: Array<[string, number[], number[]]> = [
  ["29 Nov", [3, 3, 2, 3, 3, 3, 3, 3], [2, 3, 2, 2, 3, 2, 2, 3]],
  ["28 Nov", [3, 2, 3, 3, 1, 3, 3, 2], [2, 2, 3, 1, 2, 3, 2, 2]],
  ["27 Nov", [2, 2, 2, 3, 2, 2, 0, 2], [2, 2, 3, 1, 3, 3, 3, 2]],
  ["26 Nov", [3, 3], []],
];
const at = (day: number, hour: number) =>
  new Date(Date.UTC(2026, 10, day, hour, 10)).toISOString();
// An example evening player: most attacks between 20:00 and 23:00 UTC.
const CLOCK_ATTACKS = [
  20, 21, 21, 22, 22, 22, 20, 21, 23, 21, 22, 6, 21, 20, 22, 21, 9, 22,
].flatMap((h, i) => [at(1 + (i % 28), h)]);
const CLOCK_DEFENSES = [2, 7, 9, 12, 13, 15, 16, 18, 19, 22, 1, 11, 14, 17].map((h, i) =>
  at(1 + i, h),
);
const PATH: PathPoint[] = [
  5018, 5031, 4962, 4970, 5040, 5026, 5072, 5090, 5068, 5121, 5146, 5162,
].map((end, i) => ({
  key: String(i),
  label: `${18 + i} Nov`,
  end,
  gain: 280,
  loss: -260,
  net: 20,
}));

const pct = (v: number) => `${(v * 100).toFixed(1)}%`;

export default function SystemPage() {
  return (
    <main id="main-content" tabIndex={-1} className="ds">
      <Sky hero>
        <div className="wrap ds-hero">
          <div className="ds-lead">
            <p className="t-label">Clash Lens design system</p>
            <h1 className="t-display">Dawn over the ladder</h1>
            <p className="lede">
              A pixel sky that pales to a horizon; what ranks stands on it. Solid is
              proven, dithered is an estimate or still to come. Corners lose one pixel.
            </p>
          </div>
          <Podium
            label="Podium"
            places={LEADERS.slice(0, 3).map((e, i) => ({
              key: e.tag,
              to: "#podium",
              title: e.name,
              value: e.trophies.toLocaleString("en-GB"),
              note: i === 0 ? "leads by 9" : `${LEADERS[0].trophies - e.trophies} behind`,
              label: e.name,
            }))}
          />
        </div>
      </Sky>

      <div className="wrap ds-body">
        <section className="ds-sec" id="colour">
          <h2 className="t-title">Colour</h2>
          <p className="ds-say">One solid colour per meaning. No tints.</p>
          <ul className="ds-swatches">
            {COLOURS.map(([v, name]) => (
              <li key={v}>
                <i style={{ background: `var(${v})` }} />
                <b>{name}</b>
                <code>{v}</code>
              </li>
            ))}
          </ul>
        </section>

        <section className="ds-sec" id="type">
          <h2 className="t-title">Type and numbers</h2>
          <p className="ds-say">
            Tomorrow for headings, Saira for every number (tabular), Reddit Sans for
            words.
          </p>
          <div className="ds-type">
            <p className="t-display">5,634</p>
            <p className="t-title">Close behind</p>
            <p className="lede">Every attack and defense as it lands.</p>
            <p className="ds-nums t-num">
              1,140 <Delta value={217} /> <Delta value={-24} />
            </p>
          </div>
        </section>

        <section className="ds-sec" id="podium">
          <h2 className="t-title">Podium</h2>
          <p className="ds-say">
            The top three on stepped blocks, gold, silver, bronze. Armies stand on theirs.
          </p>
          <div className="ds-podium-army">
            <Podium
              label="Armies podium"
              places={ARMIES.map((r) => ({
                key: r.key,
                to: "#podium",
                title: r.label,
                value: pct(r.usageRate),
                note: (
                  <>
                    <PixelStar /> {pct(starShares(r)[0])}
                  </>
                ),
                art: <RowArt unitKey={r.key} />,
                label: r.label,
              }))}
            />
          </div>
        </section>

        <section className="ds-sec" id="rungs">
          <h2 className="t-title">Ranking row</h2>
          <p className="ds-say">
            Blue is a player’s trophies, the track the gap still to close to the leader’s
            gold line. Hover, press and focus show on the row.
          </p>
          <RungList
            start={4}
            top={LEADERS[0].trophies}
            topLabel="Leader 5,634"
            rungs={LEADERS.slice(3).map((e, i) => ({
              key: e.tag,
              to: "#rungs",
              rank: i + 4,
              name: e.name,
              trophies: e.trophies,
              change: <Delta value={e.change} />,
            }))}
          />
        </section>

        <section className="ds-sec" id="ladder">
          <h2 className="t-title">Win ladder</h2>
          <p className="ds-say">
            Every army against the average 3-star rate: one block a point, green better,
            red worse. 5 Oct – 1 Nov 2026, top 1,000.
          </p>
          <WinLadder
            rows={REAL}
            avg={0.709}
            onOpen={() => undefined}
            canOpen={() => true}
            lit={null}
          />
        </section>

        <section className="ds-sec" id="tiles">
          <h2 className="t-title">Battles and stars</h2>
          <p className="ds-say">
            Eight a day. A tile is the trophies over a tray of stars; dithered slots are
            still to come.
          </p>
          <div className="ds-tiles">
            <Slots slots={ATTACKS} side="attack" size="lg" pending={1} />
            <Slots slots={DEFENSES} side="defense" size="lg" />
            <p className="ds-stars">
              <StarRow count={3} /> <StarRow count={2} /> <StarRow count={1} />{" "}
              <StarRow count={0} />
              <PixelStar px={4} />
            </p>
          </div>
        </section>

        <section className="ds-sec" id="place">
          <h2 className="t-title">Projected place</h2>
          <p className="ds-say">
            The likely range is dithered, densest in its middle half. The mark is the
            projected place.
          </p>
          <div className="ds-place">
            <p className="t-label">
              Projected place at Reset <b className="t-num ds-proj">#1,140</b>
            </p>
            <RangeMeter
              low={1105}
              high={1190}
              mid={1140}
              domain={[1050, 1300]}
              invert
              label="Projected place 1,140, likely between 1,105 and 1,190"
            />
          </div>
        </section>

        <section className="ds-sec" id="medals">
          <h2 className="t-title">Usage bar</h2>
          <p className="ds-say">
            Length is how often an army is used; gold, silver, bronze and red are how its
            attacks end.
          </p>
          <div className="ds-medals">
            {ARMIES.map((r) => (
              <p key={r.key}>
                <span>{r.label}</span>
                <b className="t-num">{pct(r.usageRate)}</b>
                <MedalBar row={r} scale={0.3} />
              </p>
            ))}
            <MedalKey />
          </div>
        </section>

        <section className="ds-sec" id="step">
          <h2 className="t-title">Trophy step</h2>
          <p className="ds-say">
            One player's total as a gold step on the horizon, their live place on top.
          </p>
          <div className="ds-step">
            <TrophyStep place="#3" value="5,217">
              <span>trophies</span>
              <span>+217 today</span>
            </TrophyStep>
          </div>
        </section>

        <section className="ds-sec" id="plates">
          <h2 className="t-title">Places and rails</h2>
          <p className="ds-say">
            First, second and third keep the podium's colours in any list. A thin rail
            under a name runs to the leader's gold line; yours is orange.
          </p>
          <ol className="ds-plates">
            {LEADERS.slice(0, 5).map((e, i) => (
              <li key={e.tag} className={i === 2 ? "is-you" : undefined}>
                <span className="t-num">
                  {i < 3 ? <span className={`plate p${i + 1}`}>{i + 1}</span> : i + 1}
                </span>
                <span>
                  <b>{e.name}</b>
                  <span className="mini-rail">
                    <i
                      style={{ width: `${((e.trophies - 5350) / (5634 - 5350)) * 100}%` }}
                    />
                  </span>
                </span>
                <b className="t-num">{e.trophies.toLocaleString("en-GB")}</b>
              </li>
            ))}
          </ol>
        </section>

        <section className="ds-sec" id="star-tiles">
          <h2 className="t-title">A day in star tiles</h2>
          <p className="ds-say">
            Each battle is one tile in its medal: gold 3 stars down to ruby 0. Down a
            column of days they show a Season's form; a dot is a battle still to come.
          </p>
          <div className="ds-days">
            {DAYS.map(([d, a, def]) => (
              <p key={d}>
                <b>{d}</b>
                <StarTiles
                  side="attack"
                  events={a.map((stars, i) => ({ stars, battleTimestamp: at(1, i) }))}
                />
                <StarTiles
                  side="defense"
                  events={def.map((stars, i) => ({ stars, battleTimestamp: at(1, i) }))}
                />
              </p>
            ))}
            <MedalKey />
          </div>
        </section>

        <section className="ds-sec" id="clock">
          <h2 className="t-title">Battle clock</h2>
          <p className="ds-say">
            When battles land, Reset to Reset, an hour a column. The sentence names the
            busiest three hours; their stretch of the line turns gold.
          </p>
          <BattleClock attacks={CLOCK_ATTACKS} defenses={CLOCK_DEFENSES} />
        </section>

        <section className="ds-sec" id="path">
          <h2 className="t-title">Trophy path</h2>
          <p className="ds-say">
            A total holds from one Reset to the next, so each day is a flat step.
          </p>
          <PathChart points={PATH} height={180} />
        </section>

        <section className="ds-sec" id="empty">
          <h2 className="t-title">Nothing to show</h2>
          <p className="ds-say">
            A lens when there is nothing yet, a rain cloud when something failed.
          </p>
          <div className="ds-empty">
            <div className="empty">
              <p className="t-title">No standings yet.</p>
            </div>
            <div className="empty is-error">
              <p className="t-title">Rankings could not be read.</p>
            </div>
          </div>
        </section>

        <section className="ds-sec" id="controls">
          <h2 className="t-title">Controls</h2>
          <p className="ds-say">A control is a word or an icon. Icons carry a tooltip.</p>
          <div className="ds-controls">
            <button type="button" className="btn">
              Find
            </button>
            <button type="button" className="btn btn-gold">
              Find
            </button>
            <button type="button" className="btn btn-sky">
              Create account
            </button>
            <button type="button" className="btn btn-quiet">
              Sign in
            </button>
            <IconButton icon="search" label="Find a player" />
            <IconButton icon="down" label="Highest first" />
            <input
              className="input ds-input"
              placeholder="Find a player by name or #tag"
            />
            <select className="select ds-select" defaultValue="1000">
              <option value="1000">Top 1,000 players</option>
            </select>
            <nav className="switch" aria-label="Example switch">
              <a href="#controls" aria-current="page">
                Armies
              </a>
              <a href="#controls">Unit usage</a>
            </nav>
            <span className="ds-icons" aria-hidden="true">
              {(["trophy", "sword", "shield", "clock", "users", "eye"] as const).map(
                (n) => (
                  <Icon key={n} name={n} />
                ),
              )}
            </span>
          </div>
        </section>

        <section className="ds-sec" id="ground">
          <h2 className="t-title">Ground</h2>
          <p className="ds-say">
            The sky's other end: every page stands on grass, with a few trees. Fewer on a
            phone.
          </p>
          <div className="ds-ground">
            <Ground />
          </div>
        </section>

        <section className="ds-sec" id="dither">
          <h2 className="t-title">Dither</h2>
          <p className="ds-say">Three densities of any solid colour.</p>
          <div className="ds-dither">
            <i className="dz-1" />
            <i className="dz-2" />
            <i className="dz-3" />
            <i />
          </div>
        </section>
      </div>
    </main>
  );
}
