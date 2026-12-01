import { useState, type ReactNode } from "react";
import { Link, useLoaderData, useLocation, useNavigate } from "react-router";
import type { GroupCompareLoaderData } from "../routes/account.groups.$groupId";
import type { ComparedPlayer, DayResult, MemberStatus } from "../lib/group-comparison";
import { formatAge } from "../lib/age-format";
import { dayRange } from "../lib/date-format";
import { leftLine } from "../lib/left-legend";
import { canonicalPlayerPath } from "../lib/player-tag";
import { expireSeasonTrophies, useSeasonEnded } from "../lib/season-end";
import { Sky } from "../ui/sky";
import { DayBars } from "../ui/charts";
import { Icon } from "../ui/icons";
import { Delta, Notice, Stars, dayDate, num, signed } from "../ui/parts";
import "./compare.css";

export { loader } from "./data/compare.server";

export function meta() {
  return [{ title: "Compare · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

const SORTS = {
  trophies: "Trophies",
  net: "Gain",
  attack: "Attack",
  defense: "Defense",
} as const;
type SortKey = keyof typeof SORTS;
const METRICS = { net: "Gain", attack: "Attack", defense: "Defense" } as const;
type Metric = keyof typeof METRICS;

const STATUS: Record<MemberStatus, string> = {
  tracking: "",
  checking: "Looking up this player…",
  unknown: "Not looked up yet",
  not_found: "Tag not found in Clash of Clans",
  not_in_legend: "Not in Legend League",
  uncertain: "Not confirmed in Legend League",
  failed: "Lookup failed; open the player to retry",
};

/** What an order ranks by, bigger first, then average stars to break a tie. */
function rankBy(p: ComparedPlayer, sort: SortKey): [number, number] | null {
  const { attack, defense } = p;
  if (sort === "trophies") return p.trophies === null ? null : [p.trophies, 0];
  if (sort === "net") return p.net === null ? null : [p.net, 0];
  if (sort === "attack")
    return attack.count === 0
      ? null
      : [attack.threeStars / attack.count, attack.stars / attack.count];
  return defense.count === 0
    ? null
    : [1 - defense.starCounts[3] / defense.count, -defense.stars / defense.count];
}
const byRank = (a: [number, number], b: [number, number]) => b[0] - a[0] || b[1] - a[1];
function sortPlayers(players: ComparedPlayer[], sort: SortKey) {
  return [...players].sort((l, r) => {
    const a = rankBy(l, sort);
    const b = rankBy(r, sort);
    if (a === null || b === null)
      return a === b ? l.tag.localeCompare(r.tag) : a === null ? 1 : -1;
    return byRank(a, b) || l.tag.localeCompare(r.tag);
  });
}
/** Who leads a measure, ties included; nobody when all tie or fewer than two have one. */
function leaders(players: ComparedPlayer[], sort: SortKey) {
  const ranked = players.flatMap((p) => {
    const rank = rankBy(p, sort);
    return rank === null ? [] : [{ tag: p.tag, rank }];
  });
  const best = ranked.reduce<[number, number] | null>(
    (top, e) => (top === null || byRank(e.rank, top) < 0 ? e.rank : top),
    null,
  );
  const top = ranked.filter((e) => best !== null && byRank(e.rank, best) === 0);
  return new Set(top.length === ranked.length ? [] : top.map((e) => e.tag));
}
const plural = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`;
const pct = (v: number) => `${Math.round(v * 100)}%`;

export default function ComparePage() {
  const { comparison, days, sort, notFound, tooLarge, error } =
    useLoaderData() as GroupCompareLoaderData;
  const location = useLocation();
  const navigate = useNavigate();
  const seasonEnded = useSeasonEnded(comparison?.calendar.season_end ?? null);
  const [picked, setPicked] = useState<Metric>("net");
  const [hovered, setHovered] = useState<string | null>(null);
  const [pinned, setPinned] = useState<string | null>(null);
  const lit = hovered ?? pinned;
  const metric: Metric = sort === "trophies" ? picked : sort;

  if (comparison === null)
    return (
      <main id="main-content" tabIndex={-1}>
        <div className="wrap gate">
          <Link className="crumbs" to="/account/watchlists">
            Watchlists
          </Link>
          <h1 className="t-display">
            {notFound ? "Watchlist not found" : "Comparison unavailable"}
          </h1>
          {notFound ? (
            <p className="lede">
              This watchlist does not exist or belongs to another account.
            </p>
          ) : null}
          {tooLarge !== null ? (
            <p className="lede">
              Comparisons show up to 20 players at once ({tooLarge}). Edit the watchlist
              or make a smaller one.
            </p>
          ) : null}
          {error ? (
            <Notice tone="bad">
              {error.error.message}{" "}
              <a href={`${location.pathname}${location.search}`}>Try again</a>
            </Notice>
          ) : null}
        </div>
      </main>
    );

  const players = sortPlayers(
    seasonEnded ? comparison.players.map(expireSeasonTrophies) : comparison.players,
    sort,
  );
  const colors = colorsFor(comparison.players);
  const waiting = comparison.players.filter((p) => p.status !== "tracking").length;
  const retired = comparison.dayStarts.filter((_, i) =>
    comparison.players.some((p) => p.days[i].state === "retired"),
  ).length;
  const hasYou = comparison.players.some((p) => p.you);
  const watched = comparison.players.filter((p) => p.inGroup).length;
  const yours = comparison.players.length - watched;
  const leads = {
    net: leaders(players, "net"),
    attack: leaders(players, "attack"),
    defense: leaders(players, "defense"),
  };
  const query = (next: { days?: number; sort?: SortKey }) =>
    `?days=${next.days ?? days}&sort=${next.sort ?? sort}`;
  const showVs = comparison.players.some((p) => p.vsGroup !== null);
  const ages = new Set(
    comparison.players.map((p) =>
      p.freshness === "stale" && p.ageSeconds !== null ? formatAge(p.ageSeconds) : null,
    ),
  );
  const sharedAge = ages.size === 1 ? [...ages][0] : null;
  const back = {
    back: { to: `${location.pathname}${location.search}`, label: comparison.name },
  };
  const head = (key: SortKey, label: ReactNode, sub?: string) => (
    <th
      scope="col"
      className={`c-${key}${key === sort ? " sorted" : ""}`}
      aria-sort={key === sort ? "descending" : undefined}
    >
      <Link to={query({ sort: key })} preventScrollReset replace className="cp-th">
        {label}
      </Link>
      {sub ? <span className="cp-th-sub">{sub}</span> : null}
    </th>
  );

  return (
    <main id="main-content" tabIndex={-1} className="cp">
      <Sky>
        <div className="wrap cp-head">
          <Link className="crumbs" to="/account/watchlists">
            Watchlists
          </Link>
          <div className="cp-title">
            <h1 className="t-display">{comparison.name}</h1>
            <Link
              className="icon-btn"
              to={`/account/watchlists?group=${comparison.groupId}&panel=edit#group-${comparison.groupId}`}
              aria-label="Edit players"
              data-tip="Edit players"
              data-tip-side="left"
            >
              <Icon name="edit" />
            </Link>
          </div>
          <p className="cp-meta">
            <span>
              {watched} watched{yours > 0 ? ` + ${yours} yours` : ""}
            </span>
            <span>{dayRange(comparison.dayStarts)}</span>
            {sharedAge ? <span>Trophies read {sharedAge} ago</span> : null}
          </p>
          <nav className="switch" aria-label="Days compared">
            {comparison.limits.comparison_days.map((v) => (
              <Link
                key={v}
                to={query({ days: v })}
                aria-current={v === days ? "page" : undefined}
                preventScrollReset
                replace
              >
                {v} days
              </Link>
            ))}
          </nav>
        </div>
      </Sky>

      <div className="wrap cp-body">
        {retired > 0 ? (
          <Notice>
            For {retired} of these days some players’ history is no longer kept. Those
            days are never counted as zero.
          </Notice>
        ) : null}
        {waiting > 0 ? (
          <Notice>
            {waiting === 1 ? "1 player is" : `${waiting} players are`} not tracked right
            now; the reason is under each name. Nothing missing is filled in.
          </Notice>
        ) : null}
        {!hasYou ? (
          <Notice>
            <Link to="/account/verify-player">Link your own player</Link> to see yourself
            beside this watchlist.
          </Notice>
        ) : null}

        {comparison.players.length === 0 ? (
          <section className="empty">
            <p className="t-title">No players in this watchlist yet</p>
            <Link
              className="btn btn-sky"
              to={`/account/watchlists?group=${comparison.groupId}&panel=add#group-${comparison.groupId}`}
            >
              Add players
            </Link>
          </section>
        ) : (
          <>
            <Race
              players={players}
              colors={colors}
              dayStarts={comparison.dayStarts}
              lit={lit}
              onHover={setHovered}
              onPin={(t) => setPinned((c) => (c === t ? null : t))}
            />
            <div className="cp-phone-tools">
              <div className="switch" role="group" aria-label="Show on each row">
                {(Object.keys(METRICS) as Metric[]).map((k) => (
                  <button
                    key={k}
                    type="button"
                    aria-pressed={k === metric}
                    onClick={() => {
                      setPicked(k);
                      void navigate(query({ sort: k }), {
                        replace: true,
                        preventScrollReset: true,
                      });
                    }}
                  >
                    {METRICS[k]}
                  </button>
                ))}
              </div>
            </div>
            <table className="cp-table" data-metric={metric}>
              <caption className="sr">
                {comparison.name}: {days}-day comparison sorted by {SORTS[sort]}
              </caption>
              <thead>
                <tr>
                  <th scope="col" className="c-player">
                    Player
                  </th>
                  {head("trophies", "Trophies")}
                  <th scope="col" className="c-today">
                    Today
                  </th>
                  {head("net", `${days}-day gain`)}
                  {showVs ? (
                    <th scope="col" className="c-vs">
                      Lead
                      <span className="cp-th-sub">a day vs each</span>
                    </th>
                  ) : null}
                  {head("attack", "Attack", "triples, avg ★")}
                  {head("defense", "Defense", "held, avg ★")}
                  <th scope="col" className="c-go">
                    <span className="sr">Details</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {players.map((p) => (
                  <Row
                    key={p.tag}
                    p={p}
                    days={days}
                    showVs={showVs}
                    sharedAge={sharedAge !== null}
                    lead={{
                      net: leads.net.has(p.tag),
                      attack: leads.attack.has(p.tag),
                      defense: leads.defense.has(p.tag),
                    }}
                    lit={p.tag === lit}
                    color={colors.get(p.tag)}
                    back={back}
                    onHover={setHovered}
                    onPin={(t) => setPinned((c) => (c === t ? null : t))}
                  />
                ))}
              </tbody>
            </table>
            {leads.net.size + leads.attack.size + leads.defense.size > 0 ? (
              <p className="t-small cp-keys">
                The best in this watchlist is{" "}
                <span className="cp-best">underlined in gold</span>.
              </p>
            ) : null}
          </>
        )}
      </div>
    </main>
  );
}

function Lead({ on }: { on: boolean }) {
  return on ? <span className="sr">, best in this watchlist</span> : null;
}

function Row({
  p,
  days,
  showVs,
  sharedAge,
  lead,
  lit,
  color,
  back,
  onHover,
  onPin,
}: {
  color?: string;
  p: ComparedPlayer;
  days: number;
  showVs: boolean;
  sharedAge: boolean;
  lead: Record<"net" | "attack" | "defense", boolean>;
  lit: boolean;
  back: { back: { to: string; label: string } };
  onHover: (t: string | null) => void;
  onPin: (t: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const { attack, defense } = p;
  const triples = attack.count ? attack.threeStars / attack.count : 0;
  const held = defense.count ? 1 - defense.starCounts[3] / defense.count : 0;
  const id = `cp-d-${p.tag.slice(1)}`;
  const dash = <span className="muted">–</span>;
  return (
    <>
      <tr
        className={`cp-row${p.you ? " is-you" : ""}${lit ? " is-lit" : ""}`}
        onPointerEnter={() => onHover(p.tag)}
        onPointerLeave={() => onHover(null)}
        onClick={(e) => {
          onPin(p.tag);
          if (!(e.target as Element).closest("a, button")) setOpen(!open);
        }}
      >
        <th scope="row" className="c-player">
          <Link className="cp-name" to={canonicalPlayerPath(p.tag)} state={back}>
            {color ? (
              <i className="cp-key" style={{ background: color }} aria-hidden="true" />
            ) : null}
            {p.name ?? p.tag}
          </Link>
          <span className="sr">
            {" "}
            {p.tag}
            {p.you ? (p.inGroup ? ", you" : ", you, not in this watchlist") : ""}
          </span>
          {p.status !== "tracking" ? (
            <span className="t-small cp-status">
              {p.leftLegendI ? leftLine(p.leftLegendI) : STATUS[p.status]}
            </span>
          ) : null}
        </th>
        <td className="c-trophies">
          {p.seasonResetPending ? (
            <span className="t-small">Season reset pending</span>
          ) : p.trophies === null ? (
            dash
          ) : (
            <>
              <span className="t-num cp-big">{num(p.trophies)}</span>
              {p.freshness === "stale" && p.ageSeconds !== null && !sharedAge ? (
                <span className="t-small cp-sub">{formatAge(p.ageSeconds)} ago</span>
              ) : null}
            </>
          )}
          {p.today?.net != null && !p.seasonResetPending ? (
            <span className="t-small cp-sub cp-today-short">
              today <Delta value={p.today.net} />
            </span>
          ) : null}
        </td>
        <td className="c-today">
          {p.today === null ? (
            dash
          ) : (
            <>
              {p.today.net === null ? (
                <span className="t-small">Not proven yet</span>
              ) : (
                <Delta value={p.today.net} />
              )}
              {p.today.attacks !== null && p.today.defenses !== null ? (
                <span className="t-small cp-sub">
                  {p.today.attacks}/8 att · {p.today.defenses}/8 def
                </span>
              ) : null}
            </>
          )}
        </td>
        <td className="c-net">
          <span className="cp-gain">
            <span>
              {p.net === null ? (
                dash
              ) : (
                <span
                  className={`t-num cp-big ${p.net > 0 ? "up" : p.net < 0 ? "down" : ""}${lead.net ? " cp-best" : ""}`}
                >
                  {signed(p.net)}
                </span>
              )}
              <Lead on={lead.net} />
              {p.countedDays < days ? (
                <span className="t-small cp-sub">
                  {p.countedDays} of {days} days
                </span>
              ) : null}
              {p.netPerDay !== null ? (
                <span className="t-small cp-sub">
                  {signed(Math.round(p.netPerDay * 10) / 10)} a day
                </span>
              ) : null}
            </span>
            <DayBars
              days={p.days.map((d, i) => ({
                key: d.start,
                value: d.net,
                label: `Day ${i + 1}`,
                partial: d.state === "partial" || d.state === "uncertain",
              }))}
              height={30}
              className="cp-bars"
            />
          </span>
        </td>
        {showVs ? (
          <td className="c-vs">
            {p.vsGroup === null ? (
              dash
            ) : (
              <Delta value={Math.round(p.vsGroup * 10) / 10} />
            )}
          </td>
        ) : null}
        <td className="c-attack">
          {attack.count === 0 ? (
            dash
          ) : (
            <>
              <span className={`t-num cp-big${lead.attack ? " cp-best" : ""}`}>
                {pct(triples)}
              </span>
              <Lead on={lead.attack} />
              <span className="t-small cp-sub">
                {(attack.stars / attack.count).toFixed(2)} ★
              </span>
            </>
          )}
        </td>
        <td className="c-defense">
          {defense.count === 0 ? (
            dash
          ) : (
            <>
              <span className={`t-num cp-big${lead.defense ? " cp-best" : ""}`}>
                {pct(held)}
              </span>
              <Lead on={lead.defense} />
              <span className="t-small cp-sub">
                {(defense.stars / defense.count).toFixed(2)} ★
              </span>
            </>
          )}
        </td>
        <td className="c-go">
          <button
            type="button"
            className="icon-btn"
            aria-expanded={open}
            aria-controls={id}
            aria-label={`Details for ${p.name ?? p.tag}`}
            data-tip={open ? "Hide details" : "Details"}
            data-tip-side="left"
            onClick={() => setOpen(!open)}
          >
            <Icon name={open ? "up" : "down"} />
          </button>
        </td>
      </tr>
      <tr id={id} className="cp-detail" hidden={!open}>
        <td colSpan={showVs ? 8 : 7}>
          <dl className="cp-facts">
            <div>
              <dt className="t-label">Today</dt>
              {p.today === null ? (
                <dd>No result</dd>
              ) : (
                <>
                  <dd>{p.today.net === null ? "Not proven yet" : signed(p.today.net)}</dd>
                  {p.today.gained !== null && p.today.lost !== null ? (
                    <dd>
                      <span className="up">+{p.today.gained}</span> won,{" "}
                      <span className="down">{lostText(p.today.lost)}</span> lost
                    </dd>
                  ) : null}
                </>
              )}
              {p.ageSeconds !== null ? (
                <dd className="t-small">Trophies read {formatAge(p.ageSeconds)} ago</dd>
              ) : null}
            </div>
            <div>
              <dt className="t-label">Last {days} days</dt>
              {attack.count + defense.count > 0 ? (
                <dd>
                  <span className="up">+{num(attack.trophies)}</span> won,{" "}
                  <span className="down">{lostText(defense.trophies)}</span> lost
                </dd>
              ) : null}
              <dd>
                {p.countedDays} of {days} days counted
              </dd>
              {p.days.some((d) => d.state !== "complete") ? (
                <dd className="t-small">{dayNotes(p.days)}</dd>
              ) : null}
            </div>
            <div>
              <dt className="t-label">Attack</dt>
              {attack.count === 0 ? (
                <dd>No attacks</dd>
              ) : (
                <>
                  <dd>
                    {pct(triples)} triples,{" "}
                    {Math.round(attack.destruction / attack.count)}% destruction
                  </dd>
                  <dd>
                    {plural(attack.count, "attack")}
                    {p.countedDays > 0
                      ? `, ${(p.countedAttacks / p.countedDays).toFixed(1)} of 8 a day`
                      : ""}
                  </dd>
                </>
              )}
            </div>
            <div>
              <dt className="t-label">Defense</dt>
              {defense.count === 0 ? (
                <dd>No defenses</dd>
              ) : (
                <>
                  <dd>
                    {pct(held)} held,{" "}
                    {lostText(Math.round((10 * defense.trophies) / defense.count) / 10)}{" "}
                    each
                  </dd>
                  <dd className="cp-split">
                    {defense.starCounts.map((c, s) => (
                      <span key={s}>
                        <Stars count={s} /> {c}
                      </span>
                    ))}
                  </dd>
                </>
              )}
            </div>
          </dl>
        </td>
      </tr>
    </>
  );
}

function dayNotes(days: DayResult[]) {
  const n = (s: DayResult["state"][]) => days.filter((d) => s.includes(d.state)).length;
  const parts = [
    n(["partial", "uncertain"])
      ? `${n(["partial", "uncertain"])} not fully recorded`
      : "",
    n(["correcting"]) ? `${n(["correcting"])} may still change` : "",
    n(["missing"]) ? `${n(["missing"])} with no result` : "",
    n(["retired"]) ? `${n(["retired"])} no longer kept` : "",
  ].filter(Boolean);
  return parts.join(", ");
}

/** Each player's running total over the days compared; the lit or own line stands out. */
/** One colour per player, kept whatever the sort: yours is orange, the rest take the series in list order. */
const SERIES = [
  "var(--s1)",
  "var(--s5)",
  "var(--s3)",
  "var(--s8)",
  "var(--s7)",
  "var(--s4)",
  "var(--s2)",
];
function colorsFor(players: ComparedPlayer[]) {
  let k = 0;
  return new Map(
    players.map((p) => [p.tag, p.you ? "var(--you)" : SERIES[k++ % SERIES.length]!]),
  );
}

/** End labels stacked so none overlap: each at least `gap` percent from the next, kept inside the plot. */
function spread(ys: number[], gap: number) {
  const order = ys.map((y, i) => ({ y, i })).sort((a, b) => a.y - b.y);
  for (let k = 1; k < order.length; k++)
    order[k]!.y = Math.max(order[k]!.y, order[k - 1]!.y + gap);
  const over = order.length ? order[order.length - 1]!.y - 100 : 0;
  if (over > 0) for (const o of order) o.y -= over;
  for (let k = order.length - 2; k >= 0; k--)
    order[k]!.y = Math.min(order[k]!.y, order[k + 1]!.y - gap);
  const out = new Array<number>(ys.length);
  for (const o of order) out[o.i] = o.y;
  return out;
}

/** Trophies lost, stored either sign: "−1,767", or "0" for none. */
function lostText(trophies: number) {
  const n = Math.abs(trophies);
  return n === 0 ? "0" : `−${n.toLocaleString("en-US", { maximumFractionDigits: 1 })}`;
}

function Race({
  players,
  colors,
  dayStarts,
  lit,
  onHover,
  onPin,
}: {
  players: ComparedPlayer[];
  colors: Map<string, string>;
  dayStarts: string[];
  lit: string | null;
  onHover: (t: string | null) => void;
  onPin: (t: string) => void;
}) {
  const lines = players
    .filter((p) => p.net !== null)
    .map((p) => {
      let run = 0;
      return { p, pts: [0, ...p.days.map((d) => (run += d.net ?? 0))] };
    });
  if (lines.length < 2 || dayStarts.length < 2) return null;
  const all = lines.flatMap((l) => l.pts);
  const lo = Math.min(0, ...all);
  const hi = Math.max(1, ...all);
  const n = dayStarts.length;
  const X = (i: number) => (i / n) * 100;
  const Y = (v: number) => (1 - (v - lo) / (hi - lo)) * 100;
  // The lit line and yours draw last, on top.
  const order = [...lines].sort(
    (a, b) => Number(a.p.tag === lit || a.p.you) - Number(b.p.tag === lit || b.p.you),
  );
  // Up to eight players each get a label; past that, the top three, you and the lit one.
  const top = new Set(
    [...lines]
      .sort((a, b) => (b.p.net ?? 0) - (a.p.net ?? 0))
      .slice(0, 3)
      .map((l) => l.p.tag),
  );
  const labelled = lines.filter(
    (l) => lines.length <= 8 || top.has(l.p.tag) || l.p.you || l.p.tag === lit,
  );
  const ys = spread(
    labelled.map((l) => Y(l.pts[l.pts.length - 1]!)),
    100 / Math.max(8, labelled.length + 1),
  );
  // One player read out in full above the plot: the lit one, else you, else the leader.
  const ranked = [...lines].sort((a, b) => (b.p.net ?? 0) - (a.p.net ?? 0));
  const focus =
    lines.find((l) => l.p.tag === lit) ?? lines.find((l) => l.p.you) ?? ranked[0]!;
  const lead = ranked[0]!.p.net ?? 0;
  const next = ranked.find((l) => l !== focus)!.p.net ?? 0;
  const mine = focus.p.net ?? 0;
  const gap =
    focus === ranked[0]
      ? mine === next
        ? "level at the top"
        : `leads by ${num(mine - next)}`
      : `${num(lead - mine)} behind ${ranked[0]!.p.name ?? ranked[0]!.p.tag}`;
  return (
    <figure
      className="race"
      data-lit={lit ? "" : undefined}
      aria-label={`Running gain over ${n} days for ${lines.length} players`}
    >
      <p className="race-focus" aria-live="polite">
        <i
          className="cp-key"
          style={{ background: colors.get(focus.p.tag) }}
          aria-hidden="true"
        />
        <b className="race-focus-name">{focus.p.name ?? focus.p.tag}</b>
        <b className="t-num">{signed(mine)}</b>
        <span className="t-small">
          in {n} days, {gap}
        </span>
      </p>
      <div className="race-plot">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          <line x1="0" x2="100" y1={Y(0)} y2={Y(0)} className="race-zero" />
          {order.map(({ p, pts }) => (
            <polyline
              key={p.tag}
              points={pts.map((v, i) => `${X(i)},${Y(v)}`).join(" ")}
              className={`race-line${p.tag === lit ? " lit" : ""}${p.you ? " you" : ""}`}
              style={{ stroke: colors.get(p.tag) }}
              onPointerEnter={() => onHover(p.tag)}
              onPointerLeave={() => onHover(null)}
              onClick={() => onPin(p.tag)}
            />
          ))}
        </svg>
        {/* Phones: the chosen player's name and gain sit at the end of their line. */}
        <span
          className={`race-tip${Y(focus.pts.at(-1)!) < 22 ? " under" : ""}`}
          style={{ top: `${Y(focus.pts.at(-1)!)}%` }}
          aria-hidden="true"
        >
          <span style={{ color: colors.get(focus.p.tag) }}>
            {focus.p.name ?? focus.p.tag}
          </span>{" "}
          <b className="t-num">{signed(mine)}</b>
        </span>
        {labelled.map(({ p, pts }, i) => (
          <button
            type="button"
            key={p.tag}
            className={`race-end${p.tag === lit ? " lit" : ""}`}
            style={{ top: `${ys[i]}%`, color: colors.get(p.tag) }}
            onPointerEnter={() => onHover(p.tag)}
            onPointerLeave={() => onHover(null)}
            onClick={() => onPin(p.tag)}
          >
            <span className="race-name">{p.name ?? p.tag}</span>{" "}
            <b>{signed(pts[pts.length - 1])}</b>
          </button>
        ))}
      </div>
      <figcaption className="race-x t-small">
        <span>{dayDate(dayStarts[0])}</span>
        <span>Running gain</span>
        <span>{dayDate(dayStarts[n - 1])}</span>
      </figcaption>
      {/* Phones: full names in a key under the chart instead of clipped end labels. */}
      <div className="race-key">
        {ranked.map(({ p, pts }) => (
          <button
            type="button"
            key={p.tag}
            aria-pressed={p.tag === lit}
            onClick={() => onPin(p.tag)}
          >
            <i
              className="cp-key"
              style={{ background: colors.get(p.tag) }}
              aria-hidden="true"
            />
            <span className="race-key-name">{p.name ?? p.tag}</span>
            <b className="t-num">{signed(pts[pts.length - 1])}</b>
          </button>
        ))}
      </div>
    </figure>
  );
}
