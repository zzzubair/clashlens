import { useState } from "react";
import { Link } from "react-router";
import { useArmies } from "../components/ArmyCards";
import {
  STRENGTH_LABELS,
  STRENGTH_ORDER,
  heldShare,
  shortResult,
  strengthLine,
  useBasesDay,
} from "../components/OpponentsCard";
import {
  baseStrength,
  trophiesGivenUp,
  type BasesMode,
  type OpponentRow,
} from "../lib/dashboard";
import {
  ARMY_MAX_DAYS,
  armyWindowLabel,
  type ArmyDays,
  type ArmyLens,
} from "../lib/dashboard-armies";
import {
  heatCells,
  type ArmiesData,
  type BasesData,
  type HeatMode,
  type SeasonData,
} from "../lib/dashboard-cards";
import { Meter, PathChart } from "../ui/charts";
import { IconButton, Stars, num, playerPath, signed } from "../ui/parts";

/** A row of words, the chosen one underlined: the site's one switch. */
function Choice<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: readonly (readonly [T, string])[];
  value: T | null;
  onChange: (value: T) => void;
}) {
  return (
    <span className="switch" role="group" aria-label={label}>
      {options.map(([key, text]) => (
        <button
          key={key}
          type="button"
          aria-pressed={key === value}
          onClick={() => onChange(key)}
        >
          {text}
        </button>
      ))}
    </span>
  );
}

function Pending({ children }: { children: string }) {
  return <p className="t-small db-pending">{children}</p>;
}

export function SeasonPath({ data }: { data: SeasonData }) {
  const points = data.days
    .filter((d) => d.endTrophies !== null || d.net !== null)
    .map((d) => ({
      key: String(d.day),
      label: `Day ${d.day}`,
      end: d.endTrophies,
      gain: d.offense,
      loss: d.defense === null ? null : -Math.abs(d.defense),
      net: d.net,
      rank: d.rank,
    }));
  if (points.length < 2)
    return <Pending>The Season path draws after two finished days.</Pending>;
  return <PathChart points={points} height={180} />;
}

const HEAT_MODES = [
  ["net", "Net"],
  ["offense", "Offense"],
  ["defense", "Defense"],
] as const;

/** Each Season day as a square: green when it gained, red when it lost. */
export function HeatGrid({ data }: { data: SeasonData }) {
  const [mode, setMode] = useState<HeatMode>("net");
  if (!data.days.length)
    return <Pending>The heat map fills in from the first finished day.</Pending>;
  const cells = heatCells(data, mode);
  return (
    <div className="db-heat">
      <Choice
        label="Heat map shows"
        options={HEAT_MODES}
        value={mode}
        onChange={setMode}
      />
      <ol className="db-heat-grid">
        {cells.map((c) => {
          const tone =
            c.value === null || c.kind === "missing"
              ? ""
              : c.value > 0
                ? " up"
                : c.value < 0
                  ? " down"
                  : "";
          const said =
            c.kind === "today"
              ? "today"
              : c.kind === "future"
                ? "to come"
                : c.kind === "missing"
                  ? "no result saved"
                  : `${signed(c.value)}${c.kind === "shield" ? ", shielded" : ""}`;
          return (
            <li
              key={c.day}
              className={`db-heat-${c.kind}${tone}`}
              title={`Day ${c.day}: ${said}`}
            >
              <span className="db-heat-day" aria-hidden="true">
                {c.day}
              </span>
              <span className="db-heat-v t-num">
                <span className="sr">Day {c.day}: </span>
                {c.kind === "played" || c.kind === "shield" ? (
                  signed(c.value)
                ) : (
                  <span className="sr">{said}</span>
                )}
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

type Window = "3" | "7" | "season";
const FORM_DAYS = [
  ["3", "3 days"],
  ["7", "7 days"],
] as const;
const CONSISTENCY_DAYS = [...FORM_DAYS, ["season", "Season"]] as const;

function waiting(data: SeasonData, days: Window) {
  return data.today !== null && data.today > 1
    ? `No results saved for the ${days === "season" ? "Season" : `last ${days} days`} yet.`
    : "Fills in after the first finished day.";
}

export function RecentForm({ data }: { data: SeasonData }) {
  const [days, setDays] = useState<Window>("7");
  const f = data.windows[days]?.form;
  return (
    <>
      <Choice label="Days" options={FORM_DAYS} value={days} onChange={setDays} />
      {!f ? (
        <Pending>{waiting(data, days)}</Pending>
      ) : (
        <dl className="db-stats">
          <div className="stat">
            <dt className="stat-k">Net, {f.counted} days</dt>
            <dd className="stat-v">{signed(f.total)}</dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Tripled</dt>
            <dd className="stat-v">
              {f.now.tripled === null ? "–" : `${Math.round(f.now.tripled * 100)}%`}
            </dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Held</dt>
            <dd className="stat-v">
              {f.now.held === null ? "–" : `${Math.round(f.now.held * 100)}%`}
            </dd>
          </div>
        </dl>
      )}
    </>
  );
}

export function Consistency({ data }: { data: SeasonData }) {
  const [days, setDays] = useState<Window>("7");
  const c = data.windows[days]?.consistency;
  return (
    <>
      <Choice label="Days" options={CONSISTENCY_DAYS} value={days} onChange={setDays} />
      {!c ? (
        <Pending>{waiting(data, days)}</Pending>
      ) : (
        <dl className="db-stats">
          <div className="stat">
            <dt className="stat-k">Triples</dt>
            <dd className="stat-v">
              {c.triples}
              <span className="muted">/{c.attacks}</span>
            </dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Per attack</dt>
            <dd className="stat-v">
              {c.perAttack === null ? "–" : c.perAttack.toFixed(1)}
            </dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Trophies missed</dt>
            <dd className="stat-v down">{num(c.missed)}</dd>
          </div>
        </dl>
      )}
    </>
  );
}

const OFFENSE_DAYS = [
  ["3", "3 days"],
  ["7", "7 days"],
  ["season", "Season"],
] as const;
const DEFENSE_DAYS = [
  ["3", "3 days"],
  ["7", "7 days"],
  ["custom", "Custom"],
] as const;

/** 3 days, 7 days, then Season on offense or any 1–28 days on defense. */
function ArmyDaysSwitch({
  lens,
  days,
  choose,
}: {
  lens: ArmyLens;
  days: ArmyDays;
  choose: (days: ArmyDays) => void;
}) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(days === "season" ? 7 : days);
  const value = days === 3 || days === 7 || days === "season" ? String(days) : "custom";
  return (
    <div className="db-army-days">
      <Choice
        label="Days"
        options={lens === "defense" ? DEFENSE_DAYS : OFFENSE_DAYS}
        value={value as "3"}
        onChange={(option: string) => {
          if (option === "custom") {
            if (days !== "season") setDraft(days);
            setOpen(!open);
            return;
          }
          setOpen(false);
          choose(option === "season" ? "season" : Number(option));
        }}
      />
      {open ? (
        <div className="db-army-custom">
          <label>
            <span className="t-small">
              Last {draft} day{draft === 1 ? "" : "s"}
            </span>
            <input
              type="range"
              min={1}
              max={ARMY_MAX_DAYS}
              value={draft}
              aria-label="Number of days"
              onChange={(e) => setDraft(Number(e.currentTarget.value))}
            />
          </label>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              setOpen(false);
              choose(draft);
            }}
          >
            Show
          </button>
        </div>
      ) : null}
    </div>
  );
}

export function Armies({ lens, data }: { lens: ArmyLens; data: ArmiesData }) {
  const { days, armies, loading, choose } = useArmies(lens, data);
  const defense = lens === "defense";
  const rows = armies?.rows.slice(0, 6) ?? [];
  return (
    <>
      <ArmyDaysSwitch lens={lens} days={days} choose={choose} />
      <p className="t-small" aria-live="polite">
        {loading
          ? "Loading…"
          : armies
            ? `${armyWindowLabel(armies)} · the tick is the Legend average`
            : "Army numbers aren’t available right now."}
      </p>
      {armies && !rows.length && !loading ? (
        <Pending>No armies counted in these days.</Pending>
      ) : null}
      {rows.length ? (
        <ol className="db-armies" aria-busy={loading}>
          {rows.map((r) => {
            const rate = r.battles ? r.threeStars / r.battles : 0;
            const base =
              r.legends && r.legends.battles
                ? r.legends.threeStars / r.legends.battles
                : null;
            return (
              // One or two battles say little: shown, but quieter.
              <li key={r.typeId} className={r.battles < 3 ? "is-few" : undefined}>
                <span className="ellipsis">{r.name}</span>
                <span className="t-small r">{r.battles}×</span>
                <Meter
                  value={rate}
                  base={base}
                  tone={defense ? "ruby" : "grass"}
                  label={`${Math.round(rate * 100)}% ${defense ? "tripled you" : "triples"}${base !== null ? `, Legends ${Math.round(base * 100)}%` : ""}`}
                />
                <span className="r t-num">{Math.round(rate * 100)}%</span>
              </li>
            );
          })}
        </ol>
      ) : null}
    </>
  );
}

const rated = (strength: string) => strength !== "early" && strength !== "unavailable";

const BASES_MODES = [
  ["held", "Held %"],
  ["trophies", "Trophies"],
] as const;

/** How hard each base you hit was, today or on an earlier day of the Season. */
export function Bases({
  tag,
  data,
  mode,
  onMode,
}: {
  tag: string;
  data: BasesData;
  mode: BasesMode;
  onMode: (mode: BasesMode) => void;
}) {
  const days = useBasesDay(tag);
  const today = data.dayNumber;
  const earlier = days.chosen !== null && today !== null && days.chosen < today;
  const day = earlier ? days.chosen : today;
  const past = earlier ? days.read.get(days.chosen as number) : undefined;
  const loading = earlier && !days.read.has(days.chosen as number);
  const rows = earlier ? (past?.rows ?? null) : data.rows;
  const pick = (next: number) => days.choose(next === today ? null : next);
  const note = loading
    ? `Loading Day ${day}…`
    : earlier && past === null
      ? `Day ${day}’s bases couldn’t be read.`
      : !rows
        ? earlier
          ? `Day ${day}’s battles aren’t saved.`
          : data.boardPending
            ? "Waiting for today’s board."
            : "No attacks saved yet today."
        : rows.length === 0
          ? earlier
            ? `No attacks on Day ${day}.`
            : "No attacks yet today."
          : null;
  const hardness = (d: OpponentRow["defenses"]) =>
    mode === "held" ? heldShare(d) : d.length && -trophiesGivenUp(d) / d.length;
  const sorted = (rows ?? [])
    .map((row) => ({ row, strength: baseStrength(row.defenses, row.legends, mode) }))
    .sort(
      (a, b) =>
        STRENGTH_ORDER.indexOf(a.strength) - STRENGTH_ORDER.indexOf(b.strength) ||
        hardness(b.row.defenses) - hardness(a.row.defenses),
    );
  // A column of dashes says nothing; one note under the table says why instead.
  const anyRated = sorted.some(({ strength }) => rated(strength));
  return (
    <>
      <div className="db-bases-bar">
        {day !== null && today !== null ? (
          <span className="db-step" role="group" aria-label="Legend day">
            <IconButton
              icon="left"
              label="Earlier Legend day"
              disabled={day <= 1}
              onClick={() => pick(day - 1)}
            />
            <span className="t-heading" aria-live="polite">
              Day {day}
              {day === today ? <span className="muted"> · today</span> : null}
            </span>
            <IconButton
              icon="right"
              label="Later Legend day"
              tipSide="left"
              disabled={day >= today}
              onClick={() => pick(day + 1)}
            />
          </span>
        ) : null}
        <Choice
          label="Rate bases by"
          options={BASES_MODES}
          value={mode}
          onChange={onMode}
        />
      </div>
      {note !== null ? (
        <p className="t-small">
          {note}{" "}
          {earlier && past === null && day !== null ? (
            <button
              type="button"
              className="link-btn tap"
              onClick={() => days.choose(day)}
            >
              Try again
            </button>
          ) : null}
        </p>
      ) : (
        <table className="db-table db-bases">
          <thead>
            <tr>
              <th scope="col">Base</th>
              <th scope="col">Your hit</th>
              {anyRated ? (
                <th scope="col" className="r">
                  {mode === "held" ? "Held vs Legends" : "Lost vs Legends"}
                </th>
              ) : null}
            </tr>
          </thead>
          <tbody>
            {sorted.map(({ row, strength }, i) => {
              const result = shortResult(row, mode, strength);
              const line = strengthLine(row, mode, strength, earlier);
              return (
                <tr key={`${row.tag}-${i}`}>
                  <td className="ellipsis">
                    <Link to={playerPath(row.tag)} className="who-name">
                      {row.name ?? row.tag}
                    </Link>
                  </td>
                  <td>
                    <Stars count={row.hit.stars} />{" "}
                    <span className="up">{signed(row.hit.trophyChange)}</span>
                  </td>
                  {anyRated ? (
                    <td className="r db-strength" title={line}>
                      {rated(strength) ? (
                        <b className={`db-s-${strength}`}>{STRENGTH_LABELS[strength]}</b>
                      ) : (
                        <span className="muted" aria-hidden="true">
                          –
                        </span>
                      )}
                      {result ? <span className="t-small"> {result}</span> : null}
                      <span className="sr">, {line}</span>
                    </td>
                  ) : null}
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {note === null && !anyRated ? (
        <p className="t-small">
          {sorted.some(({ strength }) => strength === "early")
            ? "Bases get a rating after 3 defenses."
            : "No Legend average to rate these bases against yet."}
        </p>
      ) : null}
    </>
  );
}
