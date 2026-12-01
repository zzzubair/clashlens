import { useEffect, useRef, useState } from "react";
import {
  Form,
  Link,
  useLoaderData,
  useLocation,
  useNavigate,
  useNavigation,
  useNavigationType,
  useSearchParams,
  useSubmit,
  type ShouldRevalidateFunctionArgs,
} from "react-router";
import type { loader as armiesLoader } from "./data/armies.server";
import type { Route } from "./+types/armies";
import {
  battles,
  formatRate,
  starCount,
  starRate,
  type ArmyRow,
} from "../lib/army-stats";
import type { ArmyVariantExamples } from "../lib/contracts";
import type { VariantExamplesResponse } from "../lib/variant-examples-data";
import { copyArmyLink } from "../lib/game-links";
import { publicPageMeta } from "../lib/blog";
import { seasonDates, unavailableSeasonDates } from "../lib/season-end";
import { Sky } from "../ui/sky";
import { Icon } from "../ui/icons";
import { IconButton, Notice, num } from "../ui/parts";
import { ArmyDrawing, RowArt } from "../ui/army-art";
import { LocalTimestamp } from "../components/Provenance";
import "./armies.css";

export { loader } from "./data/armies.server";

export function meta({ matches }: Route.MetaArgs) {
  return publicPageMeta(matches, {
    path: "/analytics/armies",
    title: "Legend League army analytics",
    description: "Compare usage and battle results across tracked Legend League armies.",
  });
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

// Opening or closing an army's sheet stays at the same address and reads nothing again.
export function shouldRevalidate({
  currentUrl,
  nextUrl,
  formMethod,
  defaultShouldRevalidate,
}: ShouldRevalidateFunctionArgs) {
  if (!formMethod && currentUrl.href === nextUrl.href) return false;
  return defaultShouldRevalidate;
}

const LABELS: Record<string, string> = {
  "army-types": "Armies",
  troops: "Troops",
  spells: "Spells",
  siege: "Siege Machines",
  heroes: "Heroes",
  pets: "Pets",
  equipment: "Equipment",
  "equipment-for-hero": "Hero + Equipment",
  "hero-pet": "Hero + Pet",
  "hero-equipment": "Hero + Both Equipment",
  "cc-troops": "Clan Castle Troops",
  "cc-composition": "Clan Castle army",
};
const UNIT_TYPES = [
  "troops",
  "spells",
  "siege",
  "heroes",
  "pets",
  "equipment",
  "equipment-for-hero",
  "hero-pet",
  "hero-equipment",
  "cc-troops",
];
const TOPS = [5, 10, 20, 50, 100, 200, 300, 500, 1000, 2000, 5000, 10000];
const FIRST_ROWS = 20;

const COLUMNS = {
  name: { label: "Name", value: (r: ArmyRow) => r.label },
  quantity: { label: "Quantity", value: (r: ArmyRow) => r.quantity ?? 0 },
  "usage-rate": { label: "Usage", value: (r: ArmyRow) => r.usageRate },
  "three-star-rate": { label: "3-star", value: (r: ArmyRow) => starRate(r, 3) },
  "average-trophies": {
    label: "Trophies per attack",
    value: (r: ArmyRow) => r.averageTrophies ?? 0,
  },
  "two-star-rate": { label: "2-star", value: (r: ArmyRow) => starRate(r, 2) },
  "one-star-rate": { label: "1-star", value: (r: ArmyRow) => starRate(r, 1) },
  "average-stars": { label: "Avg. stars", value: (r: ArmyRow) => r.averageStars ?? 0 },
  "average-destruction": {
    label: "Avg. destruction",
    value: (r: ArmyRow) => r.averageDestruction ?? 0,
  },
  "usage-count": { label: "Battles", value: (r: ArmyRow) => r.usageCount },
} as const;
type Column = keyof typeof COLUMNS;
type Sort = { column: Column; direction: "ascending" | "descending" };
const EXTRA: Column[] = [
  "two-star-rate",
  "one-star-rate",
  "average-stars",
  "average-destruction",
];
const collator = new Intl.Collator("en", { sensitivity: "base", numeric: true });

/** Other and unidentified armies are no army type of their own: last, with no rank. */
const leftover = (r: ArmyRow) => r.key === "army-type:1" || r.key === "army-type:2";
const shown = (r: ArmyRow): ArmyRow =>
  r.key === "army-type:2" ? { ...r, label: "Army not identified" } : r;
const namedVariants = (r: ArmyRow) =>
  r.variants?.filter((v) => v.variantId !== 0).length ?? 0;

function sorted(rows: ArmyRow[], sort: Sort) {
  const value = COLUMNS[sort.column].value;
  return [...rows].sort((a, b) => {
    const l = value(a);
    const r = value(b);
    const c =
      typeof l === "string" && typeof r === "string"
        ? collator.compare(l, r)
        : Number(l) - Number(r);
    return (
      Number(leftover(a)) - Number(leftover(b)) ||
      c * (sort.direction === "ascending" ? 1 : -1) ||
      collator.compare(a.label, b.label) ||
      a.key.localeCompare(b.key)
    );
  });
}
function nextSort(column: Column, sort: Sort): Sort {
  if (sort.column === column)
    return {
      column,
      direction: sort.direction === "ascending" ? "descending" : "ascending",
    };
  return { column, direction: column === "name" ? "ascending" : "descending" };
}
/** The usage bars' full track: the top share rounded up to a clean number. */
function usageScale(top: number) {
  const step = top <= 0.1 ? 0.01 : top <= 0.5 ? 0.05 : 0.1;
  return Math.min(1, Math.ceil(top / step - 1e-9) * step) || 1;
}
function dayList(days: number[]) {
  const runs: string[] = [];
  for (let first = 0; first < days.length;) {
    let last = first;
    while (days[last + 1] === days[last] + 1) last += 1;
    runs.push(last === first ? String(days[first]) : `${days[first]}–${days[last]}`);
    first = last + 1;
  }
  return runs.join(", ");
}
const pct = (v: number) => `${(v * 100).toFixed(1)}%`;

export default function ArmiesPage() {
  const result = useLoaderData<typeof armiesLoader>();
  const { error, historicalSummary, requestedSeason, pastSeasons } = result;
  const [params] = useSearchParams();
  const navigation = useNavigation();
  const submit = useSubmit();
  const location = useLocation();
  const navigate = useNavigate();
  const form = useRef<HTMLFormElement>(null);
  const seasonEndMs =
    requestedSeason === "current" && !historicalSummary && result.analytics
      ? Date.parse(result.analytics.seasonBounds?.end ?? "")
      : NaN;
  const seasonEnded = Number.isFinite(seasonEndMs) && Date.now() >= seasonEndMs;
  const analytics = seasonEnded ? null : result.analytics;
  const seasonEmpty = seasonEnded
    ? { previousSeasonId: result.analytics!.selection.season }
    : result.seasonEmpty;
  const historical = historicalSummary === true;
  const selected = analytics?.selection;
  const population = selected?.population ?? params.get("population") ?? "top-1000";
  // An old link's `cc=1` with Troops means Clan Castle Troops, as the loader reads it.
  const category =
    selected?.category ??
    ((params.get("category") ?? "troops") === "troops" && params.get("cc") === "1"
      ? "cc-troops"
      : params.get("category")) ??
    "army-types";
  const armyTypes = category === "army-types";
  const allPlayers = historical && !armyTypes;
  const unavailable = "selectionUnavailable" in result && result.selectionUnavailable;
  const preparing = "armyTypesPreparing" in result && result.armyTypesPreparing;
  const notAvailable = "armiesNotAvailable" in result && result.armiesNotAvailable;
  const covered = analytics?.collectionCoverage.coveredDays ?? [];
  const dayCount =
    analytics?.seasonBounds?.day_count ?? analytics?.calendar?.day_count ?? null;
  const untracked = covered.length
    ? Array.from({ length: covered[covered.length - 1] }, (_, i) => i + 1).filter(
        (d) => !covered.includes(d),
      )
    : [];

  const [chosen, setChosen] = useState<Sort | null>(null);
  const [allKey, setAllKey] = useState<string | null>(null);
  const [more, setMore] = useState(false);
  const [lit, setLit] = useState<string | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  const navigationType = useNavigationType();
  const [visit, setVisit] = useState<string | null>(null);
  const openKey =
    typeof (location.state as { army?: unknown } | null)?.army === "string"
      ? (location.state as { army: string }).army
      : null;

  // The top-bar link opens the defaults again, sorted by Usage. Opening an army, or Back from it, is not a new visit.
  if (
    !location.search &&
    !openKey &&
    navigationType === "PUSH" &&
    visit !== location.key
  ) {
    setVisit(location.key);
    setChosen(null);
    setAllKey(null);
  }
  const snapshot = "snapshot" in result ? result.snapshot : null;
  const recorded = analytics
    ? analytics.totalAttacks + (snapshot?.invalidBattleRows ?? 0)
    : 0;
  const included = analytics
    ? armyTypes
      ? analytics.totalAttacks
      : analytics.usableArmySample
    : 0;

  const columns: Column[] = armyTypes
    ? ["usage-rate", "three-star-rate", "average-trophies", "usage-count", ...EXTRA]
    : [
        ...(historical ? (["quantity"] as Column[]) : []),
        "usage-rate",
        "three-star-rate",
        "two-star-rate",
        "one-star-rate",
        ...(historical ? [] : (["average-stars", "average-destruction"] as Column[])),
        "usage-count",
      ];
  const defaultColumn =
    selected?.sort && Object.hasOwn(COLUMNS, selected.sort)
      ? (selected.sort as Column)
      : "usage-rate";
  const sort: Sort =
    chosen && (chosen.column === "name" || columns.includes(chosen.column))
      ? chosen
      : { column: defaultColumn, direction: "descending" };
  const visible =
    armyTypes && !more
      ? columns.filter((c) => !EXTRA.includes(c) || c === sort.column)
      : columns;
  const rows = analytics ? sorted(analytics.rows.map(shown), sort) : [];
  const attacks = rows.reduce((t, r) => t + r.usageCount, 0);
  const avgThree =
    armyTypes && attacks ? rows.reduce((t, r) => t + starCount(r, 3), 0) / attacks : null;
  const trophyRows = rows.filter((r) => r.averageTrophies != null);
  const trophyCount = trophyRows.reduce((t, r) => t + r.usageCount, 0);
  const avgTrophies =
    armyTypes && trophyCount
      ? trophyRows.reduce((t, r) => t + (r.averageTrophies ?? 0) * r.usageCount, 0) /
        trophyCount
      : null;
  const scale = usageScale(Math.max(0, ...rows.map((r) => r.usageRate)));
  const listKey = `${category} ${population} ${requestedSeason}`;
  const collapsed = rows.length > FIRST_ROWS + 5 && allKey !== listKey;
  const opened = rows.find((r) => r.key === openKey && namedVariants(r));
  const open = (key: string) =>
    navigate(`${location.pathname}${location.search}`, {
      state: { army: key },
      preventScrollReset: true,
    });

  // Keep the form's controls in step with the address after Back or a link.
  useEffect(() => {
    if (!form.current || navigation.state !== "idle") return;
    for (const [name, value] of Object.entries({
      population: allPlayers ? "all" : population,
      season: requestedSeason,
    })) {
      const control = form.current.elements.namedItem(name);
      if (control instanceof HTMLSelectElement) control.value = value;
    }
  }, [population, requestedSeason, allPlayers, navigation.state]);

  const query = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const k of ["cc", "offset", "sample"]) next.delete(k);
    for (const [k, v] of Object.entries(changes)) {
      if (v === null) next.delete(k);
      else next.set(k, v);
    }
    return `?${next}`;
  };
  const seasonName = (id: string) => {
    const b =
      pastSeasons.find((s) => s.id === id) ??
      (id === requestedSeason ? result.analytics?.seasonBounds : null);
    return b?.start && b.end
      ? seasonDates({ seasonStart: b.start, seasonEnd: b.end })
      : unavailableSeasonDates(id);
  };

  return (
    <main id="main-content" tabIndex={-1} className="ar">
      <Sky>
        <div className="wrap ar-head">
          <nav className="switch" aria-label="Armies view">
            <Link
              to={query({ category: "army-types", population: null, recent: null })}
              aria-current={armyTypes ? "page" : undefined}
              preventScrollReset
            >
              Armies
            </Link>
            <Link
              to={query({
                category: "troops",
                population: null,
                recent: null,
                sort:
                  params.get("sort") === "average-trophies" ? null : params.get("sort"),
              })}
              aria-current={armyTypes ? undefined : "page"}
              preventScrollReset
            >
              Unit usage
            </Link>
          </nav>
          <h1 className="t-display">
            {armyTypes ? "What wins in Legends" : "What Legends bring"}
          </h1>
          <Form
            method="get"
            ref={form}
            replace
            preventScrollReset
            className="ar-filters"
            aria-label="Army filters"
            onChange={(e) =>
              void submit(new FormData(e.currentTarget), {
                method: "get",
                replace: true,
                preventScrollReset: true,
              })
            }
          >
            <input type="hidden" name="category" value={category} />
            {snapshot ? <input type="hidden" name="recent" value="1" /> : null}
            {params.get("saved") === "1" ? (
              <input type="hidden" name="saved" value="1" />
            ) : null}
            {params.get("sort") ? (
              <input type="hidden" name="sort" value={params.get("sort")!} />
            ) : null}
            <label className="ar-field">
              <span className="sr">Players</span>
              <select
                className="select"
                name="population"
                defaultValue={allPlayers ? "all" : population}
                disabled={allPlayers}
              >
                {allPlayers ? (
                  <option value="all">All players</option>
                ) : (
                  TOPS.map((n) => (
                    <option key={n} value={`top-${n}`}>
                      Top {num(n)} players
                    </option>
                  ))
                )}
              </select>
            </label>
            <label className="ar-field">
              <span className="sr">Season</span>
              <select className="select" name="season" defaultValue={requestedSeason}>
                <option value="current">This Season</option>
                {[
                  ...pastSeasons.map((s) => s.id),
                  ...(requestedSeason !== "current" &&
                  !pastSeasons.some((s) => s.id === requestedSeason)
                    ? [requestedSeason]
                    : []),
                ].map((id) => (
                  <option key={id} value={id}>
                    {seasonName(id)}
                  </option>
                ))}
              </select>
            </label>
            <noscript>
              <button type="submit" className="btn btn-sm">
                Apply
              </button>
            </noscript>
          </Form>
          {analytics ? (
            <p className="ar-meta">
              <span>
                <b>
                  {num(armyTypes ? analytics.totalAttacks : analytics.usableArmySample)}
                </b>{" "}
                attacks
              </span>
              <span>
                {covered.length
                  ? `Days ${dayList(covered)} of ${dayCount ?? "?"}`
                  : `${analytics.selection.endDay - analytics.selection.startDay + 1} of ${dayCount ?? "?"} days`}
              </span>
              {navigation.state !== "idle" ? <span role="status">Updating…</span> : null}
            </p>
          ) : null}
        </div>
      </Sky>

      <div className="wrap ar-body">
        {!armyTypes ? (
          <nav className="switch ar-units" aria-label="Unit type">
            {[
              ...UNIT_TYPES.filter(
                (u) => !historical || UNIT_TYPES.indexOf(u) < 6 || u === category,
              ),
              ...(category === "cc-composition" ? ["cc-composition"] : []),
            ].map((u) => (
              <Link
                key={u}
                to={query({ category: u })}
                aria-current={u === category ? "page" : undefined}
                replace
                preventScrollReset
              >
                {LABELS[u]}
              </Link>
            ))}
          </nav>
        ) : null}
        {error && !unavailable ? <Notice tone="bad">{error.error.message}</Notice> : null}
        {snapshot ? (
          <Notice>
            Recent Legend battles from the top {num(snapshot.playerCount)} players,
            fetched <LocalTimestamp value={snapshot.fetchedAt} />. A saved sample: some
            days are missing. <Link to="?saved=1">Completed-day stats</Link>
          </Notice>
        ) : null}
        {seasonEmpty || unavailable || (!analytics && !error) ? (
          <section className="empty" aria-live="polite">
            <p className="t-title">
              {seasonEmpty
                ? "A new Season is underway"
                : preparing
                  ? "Army types are being prepared"
                  : notAvailable
                    ? "No armies saved for this Season"
                    : "No army stats for this Season yet"}
            </p>
            <p className="lede">
              {seasonEmpty
                ? "Stats appear after the first Legend day ends."
                : (error?.error.message ??
                  "This selection lacks the complete daily records it needs. Try another player group.")}
            </p>
            {seasonEmpty && pastSeasons.length ? (
              <Link
                className="btn btn-sky"
                to={`?season=${encodeURIComponent(pastSeasons[0].id)}`}
              >
                See last Season
              </Link>
            ) : null}
            {preparing ? (
              <Link className="btn" to={query({ category: "troops" })}>
                See Unit usage
              </Link>
            ) : null}
            {result.recentAvailable ? (
              <Link className="btn btn-quiet" to="?recent=1">
                See recent battles
              </Link>
            ) : null}
          </section>
        ) : null}

        {analytics ? (
          <section
            className="ar-stats-sec"
            aria-label="Army statistics"
            aria-busy={navigation.state !== "idle"}
          >
            {armyTypes && avgThree !== null ? (
              <WinMap
                rows={rows.filter((r) => !leftover(r))}
                avg={avgThree}
                scale={scale}
                onOpen={open}
                lit={lit}
                picked={picked}
                onPick={setPicked}
              />
            ) : null}

            <div className="ar-table-head">
              <h2 className="t-title">{LABELS[analytics.selection.category]}</h2>
              <div className="ar-table-tools">
                <label className="ar-sort analytics-sort-menu">
                  <span className="sr">Sort by</span>
                  <select
                    className="select"
                    value={sort.column}
                    onChange={(e) => setChosen(nextSort(e.target.value as Column, sort))}
                  >
                    {(["name", ...columns] as Column[]).map((c) => (
                      <option key={c} value={c}>
                        {COLUMNS[c].label}
                      </option>
                    ))}
                  </select>
                </label>
                <IconButton
                  icon={sort.direction === "ascending" ? "up" : "down"}
                  label={
                    sort.direction === "ascending"
                      ? "Lowest first, switch to highest first"
                      : "Highest first, switch to lowest first"
                  }
                  onClick={() => setChosen(nextSort(sort.column, sort))}
                />
                {armyTypes ? (
                  <button
                    type="button"
                    className="btn btn-sm btn-quiet ar-more"
                    aria-pressed={more}
                    onClick={() => setMore(!more)}
                  >
                    {more ? "Fewer columns" : "More columns"}
                  </button>
                ) : null}
              </div>
            </div>
            {untracked.length && !historical ? (
              <p className="t-small">Days not tracked: {dayList(untracked)}.</p>
            ) : null}

            <div
              className="ar-scroll"
              tabIndex={0}
              role="region"
              aria-label="Army results"
            >
              <table
                className="ar-table analytics-results-table"
                data-more={(armyTypes && more) || undefined}
              >
                <thead>
                  <tr>
                    <th scope="col" className="c-n">
                      <span className="sr">Place</span>
                    </th>
                    <Th column="name" sort={sort} onSort={setChosen} />
                    {visible.map((c) => (
                      <Th key={c} column={c} sort={sort} onSort={setChosen} />
                    ))}
                    {armyTypes ? (
                      <th scope="col" className="c-go">
                        <span className="sr">Variants</span>
                      </th>
                    ) : null}
                  </tr>
                </thead>
                <tbody>
                  {rows.length === 0 ? (
                    <tr>
                      <td colSpan={visible.length + 3}>
                        Nothing counted in this selection.
                      </td>
                    </tr>
                  ) : null}
                  {rows.map((r, i) => (
                    <Row
                      key={r.key}
                      row={r}
                      place={leftover(r) ? null : i + 1}
                      columns={visible}
                      sort={sort.column}
                      avgThree={avgThree}
                      avgTrophies={avgTrophies}
                      scale={scale}
                      hidden={collapsed && i >= FIRST_ROWS}
                      armies={armyTypes}
                      onOpen={namedVariants(r) ? () => open(r.key) : undefined}
                      onLight={setLit}
                      lit={r.key === picked || r.key === lit}
                    />
                  ))}
                </tbody>
              </table>
            </div>
            {collapsed ? (
              <button
                type="button"
                className="btn ar-all"
                onClick={() => setAllKey(listKey)}
              >
                Show all {num(rows.length)}
              </button>
            ) : null}
            {collapsed ? (
              // Without JavaScript every row shows.
              <noscript>
                <style>
                  {
                    ".ar-table tbody tr[hidden]{display:table-row}.ar-all{display:none}@media (max-width:699px){.ar-table tbody tr[hidden]{display:flex}}"
                  }
                </style>
              </noscript>
            ) : null}
            {analytics.pagination ? (
              <p className="ar-pages">
                <span className="t-small">
                  {num(analytics.rows.length)} of {num(analytics.pagination.totalRows)}
                  {analytics.pagination.totalRows > analytics.rows.length
                    ? ". Sorting applies to this page."
                    : ""}
                </span>
                {analytics.pagination.nextOffset !== null ? (
                  <Link
                    className="btn btn-sm"
                    to={query({ offset: String(analytics.pagination.nextOffset) })}
                  >
                    Next results
                  </Link>
                ) : null}
              </p>
            ) : null}
            <details className="ar-how">
              <summary className="t-heading">How these are counted</summary>
              <dl className="ar-coverage" aria-label="Battle coverage">
                <div>
                  <dt>Battles recorded</dt>
                  <dd className="t-num">{num(recorded)}</dd>
                </div>
                <div>
                  <dt>Included</dt>
                  <dd className="t-num">{num(included)}</dd>
                </div>
                <div>
                  <dt>Left out</dt>
                  <dd className="t-num">{num(recorded - included)}</dd>
                </div>
              </dl>
              <p className="lede">
                {armyTypes
                  ? `Every attack counts, even when its army could not be read. Differences beside 3-star and trophies per attack are against the average of every attack here: ${avgThree === null ? "–" : pct(avgThree)} 3-star${avgTrophies === null ? "" : `, ${avgTrophies.toFixed(1)} trophies`}.`
                  : "Attacks missing opponent or army details are left out."}
                {(analytics.armyStates.partial ?? 0) > 0
                  ? ` ${num(analytics.armyStates.partial)} armies are only partly readable; their known units count.`
                  : ""}
              </p>
            </details>
            {opened ? (
              <ArmySheet
                key={opened.key}
                row={opened}
                variants={sorted(opened.variants ?? [], sort).sort(
                  (a, b) => Number(a.variantId === 0) - Number(b.variantId === 0),
                )}
                audience={
                  population === "all"
                    ? "all players"
                    : `the top ${num(Number(population.slice(4)))} players`
                }
                examplesUrl={
                  historical
                    ? undefined
                    : (v) =>
                        `/resources/analytics/armies/examples?${new URLSearchParams({ population, season: analytics.selection.season, days: covered.join(","), type: String(opened.typeId), variant: String(v.variantId) })}`
                }
                onClose={() => navigate(-1)}
              />
            ) : null}
          </section>
        ) : null}
      </div>
    </main>
  );
}

function Th({
  column,
  sort,
  onSort,
}: {
  column: Column;
  sort: Sort;
  onSort: (s: Sort) => void;
}) {
  const on = sort.column === column;
  return (
    <th
      scope="col"
      className={`c-${column}`}
      aria-sort={on ? sort.direction : undefined}
      data-column={column}
    >
      <button
        type="button"
        className={`ar-th analytics-sort-button${on ? " on" : ""}`}
        data-column={column}
        onClick={() => onSort(nextSort(column, sort))}
      >
        {column === "average-trophies" ? (
          <>
            <span className="ar-long">{COLUMNS[column].label}</span>
            <span className="ar-short">Trophies</span>
          </>
        ) : (
          COLUMNS[column].label
        )}
        {on ? (
          <Icon name={sort.direction === "ascending" ? "up" : "down"} size={14} />
        ) : null}
      </button>
    </th>
  );
}

function Diff({
  value,
  clear,
  unit,
}: {
  value: number;
  clear: number;
  unit: "pts" | "";
}) {
  const shownValue =
    unit === "pts" ? Math.round(value * 1000) / 10 : Math.round(value * 10) / 10;
  const tone = Math.abs(shownValue) >= clear ? (shownValue > 0 ? "up" : "down") : "muted";
  return (
    <span className={`ar-diff ${tone}`}>
      {shownValue > 0 ? "+" : shownValue < 0 ? "−" : "±"}
      {Math.abs(shownValue).toFixed(1)}
    </span>
  );
}

/** How many battles a unit-usage rate stands on. */
function Battles({ count }: { count: number }) {
  return (
    <span className="ar-note t-small">
      {num(count)} {count === 1 ? "battle" : "battles"}
    </span>
  );
}

function Row({
  row,
  place,
  columns,
  sort,
  avgThree,
  avgTrophies,
  scale,
  hidden,
  armies,
  onOpen,
  onLight,
  lit,
}: {
  row: ArmyRow;
  place: number | null;
  columns: Column[];
  sort: Column;
  avgThree: number | null;
  avgTrophies: number | null;
  scale: number;
  hidden: boolean;
  armies: boolean;
  onOpen?: () => void;
  onLight: (key: string | null) => void;
  lit: boolean;
}) {
  const cell = (c: Column) => {
    switch (c) {
      case "usage-rate":
        return (
          <span className="ar-usage">
            <span className="t-num">{pct(row.usageRate)}</span>
            <span className="ar-bar" aria-hidden="true">
              <i style={{ width: `${(row.usageRate / scale) * 100}%` }} />
            </span>
          </span>
        );
      case "three-star-rate":
        return (
          <>
            <span className="t-num">{pct(starRate(row, 3))}</span>
            {armies ? null : <Battles count={starCount(row, 3)} />}
            {avgThree !== null && !leftover(row) ? (
              <Diff
                value={starRate(row, 3) - avgThree}
                clear={Math.round(avgThree * 50) / 10}
                unit="pts"
              />
            ) : null}
          </>
        );
      case "average-trophies":
        return row.averageTrophies == null ? (
          "–"
        ) : (
          <>
            <span className="t-num">{row.averageTrophies.toFixed(1)}</span>
            {avgTrophies !== null && !leftover(row) ? (
              <Diff
                value={row.averageTrophies - avgTrophies}
                clear={Math.round(avgTrophies * 0.5) / 10}
                unit=""
              />
            ) : null}
          </>
        );
      case "two-star-rate":
      case "one-star-rate":
        return armies ? (
          pct(COLUMNS[c].value(row) as number)
        ) : (
          <>
            {pct(COLUMNS[c].value(row) as number)}
            <Battles count={starCount(row, c === "two-star-rate" ? 2 : 1)} />
          </>
        );
      case "average-stars":
        return row.averageStars?.toFixed(2) ?? "–";
      case "average-destruction":
        return row.averageDestruction == null
          ? "–"
          : `${row.averageDestruction.toFixed(1)}%`;
      case "usage-count":
        return armies ? (
          num(row.usageCount)
        ) : (
          <>
            {num(row.usageCount)}
            <span className="ar-note t-small">of {num(row.usageDenominator)}</span>
          </>
        );
      case "quantity":
        return row.quantity == null ? "–" : num(row.quantity);
      default:
        return null;
    }
  };
  // The chart's rule, on the list too: under half a percent of attacks is too
  // few battles for its rates to count as much as the rest.
  const few = row.usageRate < 0.005;
  return (
    <tr
      hidden={hidden}
      className={
        [onOpen ? "can-open" : "", lit ? "lit" : "", few ? "is-few" : ""]
          .filter(Boolean)
          .join(" ") || undefined
      }
      onClick={onOpen}
      onMouseEnter={() => onLight(row.key)}
      onMouseLeave={() => onLight(null)}
      onFocus={() => onLight(row.key)}
      onBlur={() => onLight(null)}
    >
      <td className="c-n t-num">{place ?? ""}</td>
      <td className="c-name">
        <span className="ar-name">
          <RowArt unitKey={row.key} />
          <span className="ellipsis">{row.label}</span>
          {few ? <span className="sr">, under 0.5% of attacks</span> : null}
        </span>
      </td>
      {columns.map((c) => (
        <td
          key={c}
          className={`c-${c}${c === sort ? " sorted" : ""}`}
          // Phones label each number in its row: the header row scrolls away.
          data-label={c === "average-trophies" ? "Trophies" : COLUMNS[c].label}
        >
          {cell(c)}
        </td>
      ))}
      {armies ? (
        <td className="c-go">
          {onOpen ? (
            <button
              type="button"
              className="icon-btn"
              aria-label={`${row.label} variants`}
              data-tip="Variants"
              data-tip-side="left"
              onClick={(e) => {
                e.stopPropagation();
                onOpen();
              }}
            >
              <Icon name="right" />
            </button>
          ) : null}
        </td>
      ) : null}
    </tr>
  );
}

const NAME_H = 17;
const DOT = 9;

/** Each name's offset from its dot's corner, for the names that find a clear spot. */
function placeNames(
  points: Array<{ key: string; label: string; x: number; y: number }>,
  size: { w: number; h: number },
  line: number,
) {
  type Box = { l: number; t: number; r: number; b: number };
  const hits = (a: Box, b: Box) => a.l < b.r && b.l < a.r && a.t < b.b && b.t < a.b;
  const at = points.map((p) => ({
    ...p,
    px: (p.x / 100) * size.w,
    py: (p.y / 100) * size.h,
  }));
  const taken: Box[] = at.map(({ px, py }) => ({
    l: px - DOT,
    t: py - DOT,
    r: px + DOT,
    b: py + DOT,
  }));
  // The dashed average line runs the plot's width; no name sits on it.
  const ly = (line / 100) * size.h;
  taken.push({ l: -Infinity, t: ly - 3, r: Infinity, b: ly + 3 });
  const placed = new Map<string, { left: number; top: number }>();
  for (const { key, label, px, py } of at) {
    // About 7 pixels a letter at the names' 13px size, plus padding.
    const w = label.length * 7 + 6;
    const spots: Box[] = [
      { l: px + 11, t: py - NAME_H / 2, r: 0, b: 0 },
      { l: px - 11 - w, t: py - NAME_H / 2, r: 0, b: 0 },
      { l: px - w / 2, t: py - 11 - NAME_H, r: 0, b: 0 },
      { l: px - w / 2, t: py + 11, r: 0, b: 0 },
      { l: px - 4, t: py - 11 - NAME_H, r: 0, b: 0 },
      { l: px - 4, t: py + 11, r: 0, b: 0 },
      { l: px + 4 - w, t: py - 11 - NAME_H, r: 0, b: 0 },
      { l: px + 4 - w, t: py + 11, r: 0, b: 0 },
      // Corners, for dots crowded on every side.
      { l: px + 8, t: py - 8 - NAME_H, r: 0, b: 0 },
      { l: px + 8, t: py + 8, r: 0, b: 0 },
      { l: px - 8 - w, t: py - 8 - NAME_H, r: 0, b: 0 },
      { l: px - 8 - w, t: py + 8, r: 0, b: 0 },
    ].map((s) => ({ ...s, r: s.l + w, b: s.t + NAME_H }));
    const spot = spots.find(
      (s) =>
        s.l >= -36 &&
        s.r <= size.w + 8 &&
        s.t >= -6 &&
        s.b <= size.h + 6 &&
        !taken.some((t) => hits(s, t)),
    );
    if (!spot) continue;
    taken.push(spot);
    // The name sits inside its dot's button, whose corner is 7px up and left of the point.
    placed.set(key, { left: spot.l - (px - 7), top: spot.t - (py - 7) });
  }
  return placed;
}

/** Usage across, 3-star rate up: the popular armies to the right, the ones that land triples on top. */
function WinMap({
  rows: all,
  avg,
  scale,
  onOpen,
  lit,
  picked,
  onPick,
}: {
  rows: ArmyRow[];
  avg: number;
  scale: number;
  onOpen: (key: string) => void;
  lit: string | null;
  picked: string | null;
  onPick: (key: string | null) => void;
}) {
  // The plot's size in pixels, so names can be placed clear of each other.
  const plot = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 900, h: 380 });
  useEffect(() => {
    const el = plot.current;
    if (!el) return;
    const read = () => setSize({ w: el.clientWidth, h: el.clientHeight });
    read();
    const watch = new ResizeObserver(read);
    watch.observe(el);
    return () => watch.disconnect();
  }, []);
  // Armies under half a percent of attacks have too few battles for a fair rate.
  const rows = all.filter((r) => r.usageRate >= 0.005);
  if (rows.length < 3) return null;
  const rates = rows.map((r) => starRate(r, 3));
  const lo = Math.max(0, Math.floor((Math.min(...rates, avg) - 0.02) * 20) / 20);
  const hi = Math.min(1, Math.ceil((Math.max(...rates, avg) + 0.02) * 20) / 20);
  const y = (v: number) => (1 - (v - lo) / (hi - lo)) * 100;
  const x = (v: number) => (v / scale) * 100;
  // Name the standouts first: the most used army and the best and worst 3-star rates, then the next most used.
  const byUse = [...rows].sort((a, b) => b.usageRate - a.usageRate);
  const byRate = [...rows].sort((a, b) => starRate(b, 3) - starRate(a, 3));
  const order = [
    ...new Set(
      [byUse[0], byRate[0], byRate[byRate.length - 1], ...byUse.slice(1)].map(
        (r) => r.key,
      ),
    ),
  ];
  const focus = lit ?? picked;
  // An army under the cutoff still shows while its row is lit or picked: hollow, held inside the plot.
  const extra = rows.some((r) => r.key === focus)
    ? null
    : (all.find((r) => r.key === focus && r.usageCount > 0) ?? null);
  const shown = rows.find((r) => r.key === focus) ?? extra;
  const inside = (v: number) => Math.min(100, Math.max(0, y(v)));
  // Each name takes the first spot beside its dot (right, left, above, below)
  // that stays inside the plot and clear of the average line, every dot and every name placed
  // before it, standouts first; a name with no clear spot is left off, and its
  // dot still names its army on tap.
  const places = placeNames(
    order.map((key) => {
      const r = rows.find((row) => row.key === key)!;
      return { key, label: r.label, x: x(r.usageRate), y: y(starRate(r, 3)) };
    }),
    size,
    y(avg),
  );
  return (
    <figure
      className="wm"
      aria-label={`Each army by how often it is used and how often it lands 3 stars. Average 3-star rate ${pct(avg)}.`}
    >
      <figcaption className="wm-cap">
        {/* The chart's answer, said first. */}
        <p className="wm-answer">
          <b>{byRate[0].label}</b> lands 3 stars most often: {pct(starRate(byRate[0], 3))}
          {byRate[0] === byUse[0] ? (
            <>, and it is the most used army.</>
          ) : (
            <>
              , in {pct(byRate[0].usageRate)} of attacks. The most used,{" "}
              <b>{byUse[0].label}</b> ({pct(byUse[0].usageRate)}), lands{" "}
              {pct(starRate(byUse[0], 3))}.
            </>
          )}
        </p>
        <span className="t-label">3-star rate</span>
        <span className="t-small">
          Green above the dashed average of {pct(avg)}, red below. Armies with at least
          0.5% of attacks
        </span>
      </figcaption>
      <div className="wm-plot" ref={plot}>
        {/* The average's number sits in the axis gutter, clear of the dots. */}
        <span className="wm-avg" style={{ top: `${y(avg)}%` }}>
          <span className="t-small">{pct(avg)}</span>
        </span>
        <span className="wm-y t-small" style={{ top: 0 }}>
          {Math.round(hi * 100)}%
        </span>
        <span className="wm-y t-small" style={{ top: "100%" }}>
          {Math.round(lo * 100)}%
        </span>
        {rows.map((r) => {
          const rate = starRate(r, 3);
          const tone = rate > avg ? "good" : rate < avg ? "bad" : "";
          const on = r.key === lit || r.key === picked;
          return (
            <button
              key={r.key}
              type="button"
              className={`wm-dot ${tone}${on ? " lit" : ""}`}
              style={{ left: `${x(r.usageRate)}%`, top: `${y(rate)}%` }}
              aria-label={`${r.label}: ${pct(r.usageRate)} of attacks, ${pct(rate)} 3-star`}
              aria-pressed={r.key === picked}
              onClick={() => onPick(r.key === picked ? null : r.key)}
            >
              {places.has(r.key) && !on ? (
                <span className="wm-name" style={places.get(r.key)}>
                  {r.label}
                </span>
              ) : null}
            </button>
          );
        })}
        {extra ? (
          <span
            className="wm-dot wm-few lit"
            style={{
              left: `${x(extra.usageRate)}%`,
              top: `${inside(starRate(extra, 3))}%`,
            }}
            aria-hidden="true"
          />
        ) : null}
        {shown ? (
          <div
            className={`wm-pop${x(shown.usageRate) > 55 ? " flip" : ""}${inside(starRate(shown, 3)) > 60 ? " up" : ""}`}
            style={{
              left: `${x(shown.usageRate)}%`,
              top: `${inside(starRate(shown, 3))}%`,
            }}
            role="status"
          >
            <b>{shown.label}</b>
            <span>
              {pct(starRate(shown, 3))} 3-star, {pct(shown.usageRate)} of attacks
            </span>
            <span>
              {num(shown.usageCount)} battles
              {shown === extra ? ", too few to place fairly" : ""}
            </span>
            {namedVariants(shown) && shown.key === picked ? (
              <button
                type="button"
                className="link-btn"
                onClick={() => onOpen(shown.key)}
              >
                Variants
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
      <div className="wm-x t-small">
        <span>0%</span>
        <span className="t-label">Usage</span>
        <span>{Math.round(scale * 100)}%</span>
      </div>
    </figure>
  );
}

function ArmySheet({
  row,
  variants,
  audience,
  examplesUrl,
  onClose,
}: {
  row: ArmyRow;
  variants: ArmyRow[];
  audience: string;
  examplesUrl?: (v: ArmyRow) => string;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [openVariant, setOpenVariant] = useState<string | null>(null);
  useEffect(() => {
    if (ref.current && !ref.current.open) ref.current.showModal();
  }, []);
  const top = Math.max(0, ...variants.map((v) => v.usageRate));
  return (
    <dialog
      ref={ref}
      className="sheet ar-sheet"
      aria-labelledby="ar-sheet-h"
      onClose={onClose}
      onClick={(e) => {
        if (e.target === e.currentTarget) e.currentTarget.close();
      }}
    >
      <div className="sheet-head">
        <span className="ar-name">
          <RowArt unitKey={row.key} />
          <h2 id="ar-sheet-h" className="t-title">
            {row.label}
          </h2>
        </span>
        <IconButton
          icon="close"
          label="Close"
          tipSide="left"
          onClick={() => ref.current?.close()}
        />
      </div>
      <div className="sheet-body">
        <p className="t-small">
          {formatRate(row.usageRate)} of attacks by {audience}
        </p>
        <dl className="ar-stats">
          <div className="stat">
            <dt className="stat-k">3-star</dt>
            <dd className="stat-v">{formatRate(starRate(row, 3))}</dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Trophies per attack</dt>
            <dd className="stat-v">{row.averageTrophies?.toFixed(1) ?? "–"}</dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Battles</dt>
            <dd className="stat-v">{num(row.usageCount)}</dd>
          </div>
        </dl>
        <p className="t-small">
          2-star {formatRate(starRate(row, 2))}, 1-star {formatRate(starRate(row, 1))}
          {row.averageDestruction != null
            ? `, ${row.averageDestruction.toFixed(1)}% destruction`
            : ""}
          {row.averageMissTrophies == null
            ? ""
            : `, ${row.averageMissTrophies.toFixed(1)} trophies when short of 3 stars`}
        </p>
        <h3 className="t-heading">Variants by hero equipment</h3>
        <ol className="ar-variants">
          {variants.map((v) => {
            const isOpen = openVariant === v.key;
            const body = (
              <>
                <span className="ar-v-name">{v.label}</span>
                <span className="t-num ar-v-share">{formatRate(v.usageRate)}</span>
                <span className="ar-bar" aria-hidden="true">
                  <i style={{ width: `${top ? (v.usageRate / top) * 100 : 0}%` }} />
                </span>
                <span className="t-small ar-v-stats">
                  3-star {formatRate(starRate(v, 3))}
                  {v.averageTrophies != null
                    ? `, ${v.averageTrophies.toFixed(1)} trophies`
                    : ""}
                  , {battles(v.usageCount)}
                </span>
              </>
            );
            return (
              <li key={v.key}>
                {examplesUrl ? (
                  <button
                    type="button"
                    className="ar-v"
                    aria-expanded={isOpen}
                    onClick={() => setOpenVariant(isOpen ? null : v.key)}
                  >
                    {body}
                  </button>
                ) : (
                  <div className="ar-v">{body}</div>
                )}
                {isOpen && examplesUrl ? (
                  <Examples label={v.label} attacks={v.usageCount} url={examplesUrl(v)} />
                ) : null}
              </li>
            );
          })}
        </ol>
      </div>
    </dialog>
  );
}

function Examples({
  label,
  attacks,
  url,
}: {
  label: string;
  attacks: number;
  url: string;
}) {
  const [answer, setAnswer] = useState<VariantExamplesResponse | undefined>(undefined);
  const [attempt, setAttempt] = useState(0);
  const [all, setAll] = useState(false);
  useEffect(() => {
    setAnswer(undefined);
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15_000);
    let active = true;
    void fetch(url, {
      headers: { Accept: "application/json" },
      signal: controller.signal,
    })
      .then((r) => {
        if (!r.ok) throw new Error(String(r.status));
        return r.json() as Promise<VariantExamplesResponse>;
      })
      .then((p) => active && setAnswer(p))
      .catch(() => active && setAnswer({ examples: null }))
      .finally(() => clearTimeout(timeout));
    return () => {
      active = false;
      clearTimeout(timeout);
      controller.abort();
    };
  }, [url, attempt]);
  if (answer === undefined)
    return (
      <p className="t-small ar-ex" aria-busy="true">
        Loading armies…
      </p>
    );
  const ex: ArmyVariantExamples | null = answer.examples;
  if (ex === null)
    return (
      <p className="t-small ar-ex">
        These armies could not load.{" "}
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => setAttempt((n) => n + 1)}
        >
          Try again
        </button>
      </p>
    );
  return (
    <div className="ar-ex" aria-live="polite">
      <p className="t-small">{ex.rule} Near-identical armies count as one.</p>
      {ex.groups.length === 0 ? (
        <p className="t-small">No armies to show for these players.</p>
      ) : null}
      {ex.groups.map((g, i) =>
        i > 0 && !all ? null : (
          <div key={g.armyShareCode} className="ar-ex-army">
            <p className="ar-ex-head">
              <span>
                <b className="t-num">
                  {((attacks ? g.attacks / attacks : 0) * 100).toFixed(1)}%
                </b>{" "}
                <span className="t-small">{num(g.attacks)} attacks</span>
              </span>
              <a
                className="btn btn-sm"
                href={copyArmyLink(g.armyShareCode)}
                target="_blank"
                rel="noopener noreferrer"
                aria-label={`Copy ${label} army ${i + 1}, opens Clash of Clans`}
              >
                Copy army
              </a>
            </p>
            <ArmyDrawing code={g.armyShareCode} names={ex.armyUnits} />
          </div>
        ),
      )}
      {ex.groups.length > 1 && !all ? (
        <button
          type="button"
          className="btn btn-sm btn-quiet"
          onClick={() => setAll(true)}
        >
          Show {ex.groups.length - 1} more
        </button>
      ) : null}
    </div>
  );
}
