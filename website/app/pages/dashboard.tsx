import { Suspense, useEffect, useRef, useState, type ReactNode } from "react";
import {
  Await,
  Form,
  Link,
  useFetcher,
  useNavigation,
  useRevalidator,
  useSearchParams,
} from "react-router";
import type { OwnerChoices } from "../components/ViewAs";
import { LOOKUP_MESSAGES } from "../lib/player-lookup-text";
import { leftLine } from "../lib/left-legend";
import { retryShownPage } from "../lib/keep-page";
import type { LinkedPlayerCard } from "../lib/account-contracts";
import type { DashboardLoaderData, DashboardActionData } from "../lib/dashboard-data";
import {
  CARDS,
  CARD_IDS,
  DEFAULT_LAYOUT,
  MAX_GOAL,
  VIEW_AS_PARAM,
  dashboardQuery,
  serializeSettings,
  shownCards,
  type CardId,
  type ClockBattle,
  type DashboardSettings,
} from "../lib/dashboard";
import type { CardDataMap, CardReads, SeasonData } from "../lib/dashboard-cards";
import type { CutoffsData } from "../lib/dashboard-cards";
import { normalizePlayerTag } from "../lib/player-tag";
import { outdatedCards } from "../components/DashboardState";
import { Sky } from "../ui/sky";
import {
  Armies,
  Bases,
  Consistency,
  HeatGrid,
  RecentForm,
  SeasonPath,
} from "./dashboard-cards";
import { RangeMeter, Slots, type Slot } from "../ui/charts";
import { Icon } from "../ui/icons";
import {
  Delta,
  IconButton,
  Notice,
  nameFit,
  num,
  playerPath,
  signed,
  useNow,
} from "../ui/parts";

const OWN_DASHBOARD = "/?mine=1";

type SignedIn = Extract<DashboardLoaderData, { kind: "signed-in" }>;

function useSwitching(players: LinkedPlayerCard[]) {
  const navigation = useNavigation();
  const next = navigation.location;
  if (navigation.state !== "loading" || next?.pathname !== "/") return null;
  const tag = normalizePlayerTag(new URLSearchParams(next.search).get("player") ?? "");
  return players.find((p) => p.tag === tag) ?? null;
}

/** Whether the Legend day the page was read for has ended, checked every 30 seconds. */
function useDayOver(dayEndsMs: number) {
  const now = useNow(30_000);
  return now !== null && Number.isFinite(dayEndsMs) && now >= dayEndsMs;
}

export function Dashboard({ data }: { data: SignedIn }) {
  const switching = useSwitching(data.players);
  const fetcher = useFetcher<DashboardActionData>();
  const revalidator = useRevalidator();
  const [retrying, setRetrying] = useState(false);
  // The Clasher's own last save wins over a page read that started before it
  // landed (a player switch during a save), for the account it was made on.
  const [saved, setSaved] = useState<{
    view: string | null;
    settings: DashboardSettings;
  } | null>(null);
  const [params] = useSearchParams();
  const view = params.get(VIEW_AS_PARAM);
  // After a save, only the cards whose numbers follow the changed settings
  // (and cards just added) are read again, once the save has landed.
  const refresher = useFetcher<DashboardLoaderData>();
  const reread = useRef<{ tag: string; cards: CardId[] } | null>(null);
  const [fresh, setFresh] = useState<{ base: CardReads; cards: CardReads } | null>(null);
  const applied = useRef(fetcher.data);
  useEffect(() => {
    if (!fetcher.data?.settings || applied.current === fetcher.data) return;
    applied.current = fetcher.data;
    setSaved({ view, settings: fetcher.data.settings });
    const next = reread.current;
    reread.current = null;
    if (next?.cards.length)
      void refresher.load(
        dashboardQuery(
          { player: next.tag, cards: next.cards.join(",") },
          params.get(VIEW_AS_PARAM),
        ),
      );
  }, [fetcher.data, data.settings]);
  useEffect(() => {
    const answer = refresher.data;
    if (refresher.state === "idle" && answer?.kind === "signed-in")
      setFresh({ base: data.cards, cards: answer.cards });
  }, [refresher.state, refresher.data]);
  const settings = saved && saved.view === view ? saved.settings : data.settings;
  const selected =
    switching ?? data.players.find((p) => p.tag === data.selectedTag) ?? null;
  const viewAs = data.viewAs ?? null;
  const [editing, setEditing] = useState(false);
  const dayOver = useDayOver(data.dayEndsMs);
  const cards: CardReads = switching
    ? {}
    : fresh?.base === data.cards
      ? { ...data.cards, ...fresh.cards }
      : data.cards;
  const save = (next: DashboardSettings) => {
    if (selected)
      reread.current = {
        tag: selected.tag,
        cards: outdatedCards(
          settings,
          next,
          cards,
          (c): c is keyof CardReads => c in CARDS,
        ),
      };
    setSaved({ view, settings: next });
    fetcher.submit(
      {
        settings: JSON.stringify(serializeSettings(next)),
        idempotencyKey: fetcher.data?.idempotencyKey ?? data.idempotencyKey,
      },
      { method: "post", action: "/?index" },
    );
  };
  const layout = shownCards(settings.layout).filter(
    (id) => !(viewAs && id === "group-watch"),
  );
  // The standard page pairs the countdown with Rivals watch, so the time left sits beside the gaps to close.
  if (
    !Array.isArray(settings.layout) &&
    layout.includes("rivals-watch") &&
    layout.includes("legend-clock")
  ) {
    layout.splice(layout.indexOf("rivals-watch"), 1);
    layout.splice(layout.indexOf("legend-clock") + 1, 0, "rivals-watch");
  }
  const tracking = selected?.state === "tracking";

  return (
    <main id="main-content" tabIndex={-1} className="db">
      <h1 className="sr">Your dashboard</h1>
      <Sky hero>
        <div className="wrap db-head">
          {viewAs ? (
            <ViewAsBar viewAs={viewAs} choices={data.ownerChoices ?? null} />
          ) : null}
          {!viewAs && data.players.length > 0 ? (
            <Accounts players={data.players} selected={selected?.tag ?? null} />
          ) : null}
          {selected && viewAs !== "not-found" ? (
            <div className="db-hero">
              <div className="db-id">
                <p
                  className={`t-display db-name ${nameFit(selected.name ?? selected.tag)}`}
                >
                  {selected.name ?? selected.tag}
                </p>
                <p className="db-sub">
                  <span>{selected.tag}</span>
                  {selected.clan ? <span>{selected.clan}</span> : null}
                </p>
              </div>
              {tracking ? (
                <div className="db-now">
                  <span className="db-tr t-num">
                    {selected.trophies === null || selected.seasonResetPending
                      ? "–"
                      : num(selected.trophies)}
                  </span>
                  <span className="db-now-sub">
                    {selected.rank ? <b>#{num(selected.rank)}</b> : null}
                    {selected.today?.net != null && !dayOver ? (
                      <span>
                        <Delta value={selected.today.net} /> today
                      </span>
                    ) : null}
                  </span>
                </div>
              ) : null}
              <div className="db-tools">
                <Link
                  className="icon-btn"
                  to={playerPath(selected.tag)}
                  aria-label="Open player page"
                  data-tip="Player page"
                >
                  <Icon name="chart" />
                </Link>
                {tracking ? (
                  <IconButton
                    icon="edit"
                    label="Choose what this page shows"
                    tipSide="left"
                    onClick={() => setEditing(true)}
                  />
                ) : null}
              </div>
            </div>
          ) : null}
          {!viewAs && data.canViewAs ? (
            <ViewAsForm pinned={data.ownerChoices?.pinned ?? null} />
          ) : null}
        </div>
      </Sky>

      <div className="wrap db-body">
        {data.playersUnavailable ? (
          <Notice tone="bad">
            Your linked players could not be loaded.{" "}
            <button
              type="button"
              className="btn btn-sm"
              disabled={retrying}
              onClick={() => {
                setRetrying(true);
                void retryShownPage(() => revalidator.revalidate()).finally(() =>
                  setRetrying(false),
                );
              }}
            >
              {retrying ? "Retrying…" : "Try again"}
            </button>
          </Notice>
        ) : null}
        {dayOver && tracking ? (
          <Notice>
            A new Legend day has started.{" "}
            <a href={typeof window === "undefined" ? "/" : window.location.href}>
              Reload for today’s numbers
            </a>
          </Notice>
        ) : null}
        {viewAs === "not-found" ? null : selected === null ? (
          data.playersUnavailable ? null : (
            <section className="empty">
              <p className="t-title">Link your Clash player</p>
              <p className="lede">
                In Clash of Clans open Settings, then More Settings, and copy your player
                tag and API token. Paste both on the next page.
              </p>
              <Link className="btn btn-sky" to="/account/verify-player">
                Link player
              </Link>
            </section>
          )
        ) : selected.state === "not_in_legend" ? (
          <section className="empty">
            <p className="t-title">
              {selected.leftLegendI ? leftLine(selected.leftLegendI) : "Not in Legend I"}
            </p>
            <p className="lede">
              This page covers Legend I. Its cards come back when this account does.
            </p>
            <Link className="btn" to={playerPath(selected.tag)}>
              Open player page
            </Link>
          </section>
        ) : !tracking ? (
          <section className="empty">
            <p className="t-title">{LOOKUP_MESSAGES[selected.state]}</p>
          </section>
        ) : (
          <div
            className="db-grid"
            key={viewAs ? `view-as ${selected.tag}` : selected.tag}
          >
            {layout.map((id) => (
              <Card
                key={id}
                id={id}
                reads={cards}
                ctx={{ tag: selected.tag, settings, save }}
              />
            ))}
          </div>
        )}
      </div>
      {editing ? (
        <Customise
          settings={settings}
          saving={fetcher.state !== "idle"}
          error={fetcher.data?.error ?? null}
          onClose={() => setEditing(false)}
          onSave={(next) => {
            save(next);
            setEditing(false);
          }}
        />
      ) : null}
    </main>
  );
}

function ViewAsForm({ pinned }: { pinned: string | null }) {
  return (
    <form className="db-viewas-form" method="get" action="/">
      <label htmlFor="db-viewas" className="sr">
        View as player
      </label>
      <input
        id="db-viewas"
        className="input"
        name={VIEW_AS_PARAM}
        placeholder="View as #TAG"
        required
        autoComplete="off"
        autoCapitalize="characters"
        spellCheck={false}
      />
      <button className="btn btn-sm" type="submit">
        View
      </button>
      {pinned ? (
        <Link to={`/?${new URLSearchParams({ [VIEW_AS_PARAM]: pinned })}`}>
          Pinned {pinned}
        </Link>
      ) : null}
    </form>
  );
}

function ViewAsBar({
  viewAs,
  choices,
}: {
  viewAs: { tag: string; name: string | null } | "not-found";
  choices: OwnerChoices | null;
}) {
  const tag = viewAs === "not-found" ? null : viewAs.tag;
  const pinned = choices?.pinned ?? null;
  const hidden = (intent: string, on?: boolean) => (
    <>
      <input type="hidden" name="intent" value={intent} />
      <input type="hidden" name="tag" value={tag ?? ""} />
      <input type="hidden" name="idempotencyKey" value={choices?.idempotencyKey ?? ""} />
      {on === undefined ? null : (
        <input type="hidden" name="on" value={on ? "off" : "on"} />
      )}
    </>
  );
  return (
    <section className="db-viewas" aria-label="View as">
      {choices?.saved === "saved" ? <p role="status">Saved.</p> : null}
      {choices?.saved === "failed" ? <p role="status">Not saved. Try again.</p> : null}
      <p role="status" className="t-heading">
        {viewAs === "not-found"
          ? "No player has that tag."
          : `Viewing as ${viewAs.name ?? viewAs.tag}, read only`}
      </p>
      <div className="db-viewas-tools">
        {pinned !== null && pinned === tag ? null : (
          <a className="btn btn-sm" href="/">
            Exit
          </a>
        )}
        {pinned !== null ? (
          <a className="btn btn-sm" href={OWN_DASHBOARD}>
            My dashboard
          </a>
        ) : null}
        {tag !== null && choices !== null ? (
          <>
            <Form method="post" action="/account/view-as" replace preventScrollReset>
              {hidden(pinned === tag ? "unpin" : "pin")}
              <button className="btn btn-sm" type="submit">
                {pinned === tag ? "Unpin" : "Pin"}
              </button>
            </Form>
            {(
              [
                ["attack", "Attack alerts", choices.follow.attack],
                ["day_summary", "Day summary", choices.follow.daySummary],
              ] as const
            ).map(([intent, label, on]) => (
              <Form
                key={intent}
                method="post"
                action="/account/view-as"
                replace
                preventScrollReset
              >
                {hidden(intent, on)}
                <button
                  className="btn btn-sm"
                  type="submit"
                  role="switch"
                  aria-checked={on}
                  aria-label={`${label} for ${tag} on your Discord`}
                >
                  {label} {on ? "on" : "off"}
                </button>
              </Form>
            ))}
            {choices.discord ? null : (
              <Link to="/account/discord-alerts">Connect Discord to get these</Link>
            )}
          </>
        ) : null}
      </div>
      <ViewAsForm pinned={null} />
    </section>
  );
}

function Accounts({
  players,
  selected,
}: {
  players: LinkedPlayerCard[];
  selected: string | null;
}) {
  const [params] = useSearchParams();
  return (
    <nav className="switch db-accounts" aria-label="Your Clash players">
      {players.map((p) => {
        const next = new URLSearchParams(params);
        next.delete(VIEW_AS_PARAM);
        next.set("player", p.tag);
        return (
          <Link
            key={p.tag}
            to={`?${next}`}
            aria-current={p.tag === selected ? "page" : undefined}
            preventScrollReset
            replace
          >
            {p.name ?? p.tag}
          </Link>
        );
      })}
      <Link
        to="/account/verify-player"
        className="db-add"
        aria-label="Link another player"
        data-tip="Link player"
      >
        <Icon name="plus" size={18} />
      </Link>
    </nav>
  );
}

type Read<K extends CardId> = CardReads[K];

function Card({ id, reads, ctx }: { id: CardId; reads: CardReads; ctx: CardContext }) {
  const settings = ctx.settings;
  const read = reads[id] as Read<typeof id> | undefined;
  const wide = id === "legend-day" || id === "season-graph" || id === "heat-map";
  return (
    <section
      className={`db-card db-${id}${wide ? " wide" : ""}`}
      aria-labelledby={`db-${id}-h`}
      data-card={id}
    >
      <h2 id={`db-${id}-h`} className="t-title db-card-h">
        {id === "goal" ? `Goal: top ${num(settings.goal)}` : CARDS[id].title}
      </h2>
      {read === undefined ? (
        <p className="t-small">Not loaded.</p>
      ) : (
        <Suspense fallback={<div className="db-wait" aria-busy="true" />}>
          <Await
            resolve={read}
            errorElement={<p className="t-small">Could not load. Reload to try again.</p>}
          >
            {(value) =>
              value === null ? (
                <p className="t-small">Could not load this time.</p>
              ) : (
                <CardBody id={id} value={value as never} ctx={ctx} />
              )
            }
          </Await>
        </Suspense>
      )}
    </section>
  );
}

/** What a card needs beyond its own numbers: whose they are, and the saved choices. */
interface CardContext {
  tag: string;
  settings: DashboardSettings;
  save: (next: DashboardSettings) => void;
}

function CardBody({
  id,
  value,
  ctx,
}: {
  id: CardId;
  value: CardDataMap[CardId];
  ctx: CardContext;
}) {
  switch (id) {
    case "legend-day":
      return <LegendDay data={value as CardDataMap["legend-day"]} />;
    case "legend-clock":
      return <Clock data={value as CardDataMap["legend-clock"]} />;
    case "cutoffs":
      return <Cutoffs data={value as CutoffsData} />;
    case "rivals-watch":
      return <Rivals data={value as CardDataMap["rivals-watch"]} />;
    case "season-graph":
      return <SeasonPath data={value as SeasonData} />;
    case "heat-map":
      return <HeatGrid data={value as SeasonData} />;
    case "recent-form":
      return <RecentForm data={value as SeasonData} />;
    case "offense-consistency":
      return <Consistency data={value as SeasonData} />;
    case "goal":
      return <Goal data={value as CardDataMap["goal"]} />;
    case "group-watch":
      return <Group data={value as CardDataMap["group-watch"]} />;
    case "armies-defense":
    case "armies-offense":
      return (
        <Armies
          lens={id === "armies-defense" ? "defense" : "offense"}
          data={value as CardDataMap["armies-defense"]}
        />
      );
    case "bases":
      return (
        <Bases
          tag={ctx.tag}
          data={value as CardDataMap["bases"]}
          mode={ctx.settings.basesMode}
          onMode={(basesMode) => ctx.save({ ...ctx.settings, basesMode })}
        />
      );
    default:
      return null;
  }
}

function slotsFrom(battles: ClockBattle[], kind: "attack" | "defense"): Slot[] {
  return battles
    .filter((b) => b.kind === kind)
    .sort((a, b) => a.at - b.at)
    .map((b) => ({
      trophies: b.trophyChange,
      stars: b.stars,
      label: `${b.opponent ?? ""} ${b.stars}★ ${signed(b.trophyChange)}`,
    }));
}

function LegendDay({ data }: { data: CardDataMap["legend-day"] }) {
  const day = data.day;
  if (!day) return <p className="lede">No Legend day saved yet today.</p>;
  const attacks = slotsFrom(day.battles, "attack");
  const defenses = slotsFrom(day.battles, "defense");
  const gained = day.gained ?? attacks.reduce((t, s) => t + (s?.trophies ?? 0), 0);
  const lost = day.lost ?? defenses.reduce((t, s) => t + (s?.trophies ?? 0), 0);
  const range = data.range;
  return (
    <div className="db-day">
      <div className="db-day-net">
        <span
          className={`t-num db-big ${(day.net ?? gained + lost) < 0 ? "down" : (day.net ?? gained + lost) > 0 ? "up" : ""}`}
        >
          {signed(day.net ?? gained + lost)}
        </span>
        <span className="t-label">
          Day {day.dayNumber ?? "–"}
          {day.dayCount ? ` of ${day.dayCount}` : ""} {day.complete ? "" : "so far"}
        </span>
      </div>
      <div className="db-day-sides">
        <div>
          <p className="t-label">
            <span className="up">{signed(gained)}</span> from {attacks.length} of 8
            attacks
          </p>
          <Slots slots={attacks} side="attack" size="lg" />
        </div>
        <div>
          <p className="t-label">
            <span className="down">{signed(lost)}</span> from {defenses.length} of 8
            defenses
          </p>
          <Slots slots={defenses} side="defense" size="lg" />
        </div>
      </div>
      <div className="db-day-place">
        <p className="t-label">
          Projected place at Reset{" "}
          <b className="t-num db-proj">
            {data.projected ? `#${num(data.projected)}` : "–"}
          </b>
        </p>
        {range ? (
          <>
            <RangeMeter
              low={range.best}
              high={range.worst}
              mid={data.projected}
              domain={[
                Math.max(1, range.best - Math.ceil((range.worst - range.best) * 0.6 + 5)),
                range.worst + Math.ceil((range.worst - range.best) * 0.6 + 5),
              ]}
              invert
              label={`Next Reset range: #${range.best} to #${range.worst}`}
            />
            <p className="db-range t-small">
              <span>#{num(range.worst)}</span>
              <span>#{num(range.best)}</span>
            </p>
          </>
        ) : data.boardPending ? (
          <p className="t-small">Waiting for today’s board.</p>
        ) : null}
        {day.lastResetRank ? (
          <p className="t-small">Last Reset #{num(day.lastResetRank)}</p>
        ) : null}
      </div>
    </div>
  );
}

/** "05:00": the time of day in UTC, the clock Resets keep. */
function utcTime(ms: number) {
  return new Date(ms).toISOString().slice(11, 16);
}

function Clock({ data }: { data: CardDataMap["legend-clock"] }) {
  const now = useNow(30_000);
  const span = data.dayEndMs - data.dayStartMs;
  const x = (ms: number) =>
    `${Math.max(0, Math.min(1, (ms - data.dayStartMs) / span)) * 100}%`;
  const left = now === null ? null : Math.max(0, data.dayEndMs - now);
  const h = left === null ? null : Math.floor(left / 3_600_000);
  const m = left === null ? null : Math.floor((left % 3_600_000) / 60_000);
  const attacks = data.battles.filter((b) => b.kind === "attack").length;
  return (
    <div className="db-clock">
      <p className="db-clock-left">
        <span className="t-num db-big">
          {h === null ? "–" : `${h}h ${String(m).padStart(2, "0")}m`}
        </span>
        <span className="t-label">to Reset</span>
      </p>
      <div
        className="db-line"
        role="img"
        aria-label={`From Reset to Reset: ${attacks} attacks above the line, ${data.battles.length - attacks} defenses below`}
      >
        <div className="db-line-track" />
        {now !== null ? (
          <>
            <div className="db-line-done" style={{ width: x(now) }} />
            <div className="db-line-now" style={{ left: x(now) }} />
          </>
        ) : null}
        {data.battles.map((b, i) => (
          <i
            key={i}
            className={`db-tick ${b.kind}`}
            style={{ left: x(b.at) }}
            title={`${b.kind === "attack" ? "Attack" : "Defense"} ${signed(b.trophyChange)}`}
          />
        ))}
      </div>
      <p className="db-line-axis t-small">
        <span>{utcTime(data.dayStartMs)} UTC</span>
        <span>{utcTime(data.dayStartMs + span / 2)}</span>
        <span>{utcTime(data.dayEndMs)}</span>
      </p>
    </div>
  );
}

function Cutoffs({ data }: { data: CutoffsData }) {
  const you = data.live.you;
  return (
    <ol className="db-cut">
      {data.live.lines.map((l) => {
        const gap = you !== null && l.trophies !== null ? you - l.trophies : null;
        return (
          <li key={l.top} className={gap !== null && gap >= 0 ? "in" : ""}>
            <span className="t-label">Top {num(l.top)}</span>
            <span className="t-num">{num(l.trophies)}</span>
            <span className="r">
              {gap === null ? (
                ""
              ) : gap >= 0 ? (
                <span className="up">in by {num(gap)}</span>
              ) : (
                <span className="muted">{num(-gap)} short</span>
              )}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function Rivals({ data }: { data: CardDataMap["rivals-watch"] }) {
  const rows = data.live?.rows ?? data.season?.rows ?? [];
  if (!rows.length) return <p className="t-small db-pending">No board yet.</p>;
  const you = rows.find((r) => r.you);
  return (
    <table className="db-table">
      <thead>
        <tr>
          <th scope="col">Place</th>
          <th scope="col">Player</th>
          <th scope="col" className="r">
            Trophies
          </th>
          <th scope="col" className="r">
            vs you
          </th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.tag} className={r.you ? "is-you" : ""}>
            <td className="t-num">{num(r.rank)}</td>
            <td className="ellipsis">
              {r.you ? (
                <b>{r.name}</b>
              ) : (
                <Link to={playerPath(r.tag)} className="who-name">
                  {r.name}
                </Link>
              )}
            </td>
            <td className="r t-num">{num(r.trophies)}</td>
            <td className="r">
              {r.you || !you ? "" : <Delta value={r.trophies - you.trophies} />}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Goal({ data }: { data: CardDataMap["goal"] }) {
  const plan = data.plan;
  if (!plan)
    return (
      <p className="t-small db-pending">
        The goal needs the first Reset board of the Season.
      </p>
    );
  const word =
    plan.status === "ahead" ? "Ahead" : plan.status === "on" ? "On pace" : "Behind";
  return (
    <div className="db-goal">
      <p className={`db-big t-num ${plan.status === "behind" ? "down" : "up"}`}>{word}</p>
      <dl className="db-stats">
        <div className="stat">
          <dt className="stat-k">Needed per day</dt>
          <dd className="stat-v">{signed(Math.round(plan.need))}</dd>
        </div>
        <div className="stat">
          <dt className="stat-k">Your pace</dt>
          <dd className="stat-v">{signed(Math.round(plan.pace))}</dd>
        </div>
        <div className="stat">
          <dt className="stat-k">Days left</dt>
          <dd className="stat-v">{plan.daysLeft}</dd>
        </div>
      </dl>
    </div>
  );
}

function Group({ data }: { data: CardDataMap["group-watch"] }) {
  if (!data.groups.length)
    return (
      <p className="t-small">
        No watchlists yet. <Link to="/account/watchlists">Make one</Link>
      </p>
    );
  const max = Math.max(1, ...data.rows.map((r) => Math.abs(r.gain ?? 0)));
  return (
    <div className="db-group">
      <p className="t-small">
        {data.groups.find((g) => g.id === data.groupId)?.name} ·{" "}
        {data.window === "7" ? "7 days" : "this Season"} ·{" "}
        <Link to={`/account/watchlists/${data.groupId}`}>Compare</Link>
      </p>
      <ol>
        {data.rows.map((r) => (
          <li key={r.tag} className={r.you ? "is-you" : ""}>
            <Link to={playerPath(r.tag)} className="ellipsis who-name">
              {r.name}
            </Link>
            <span className="db-group-bar">
              <i
                className={(r.gain ?? 0) >= 0 ? "pos" : "neg"}
                style={{ width: `${(Math.abs(r.gain ?? 0) / max) * 100}%` }}
              />
            </span>
            <Delta value={r.gain} />
          </li>
        ))}
      </ol>
    </div>
  );
}

function Customise({
  settings,
  saving,
  error,
  onSave,
  onClose,
}: {
  settings: DashboardSettings;
  saving: boolean;
  error: string | null;
  onSave: (s: DashboardSettings) => void;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [order, setOrder] = useState<CardId[]>(shownCards(settings.layout));
  const [goal, setGoal] = useState(String(settings.goal));
  useEffect(() => ref.current?.showModal(), []);
  const hidden = CARD_IDS.filter((id) => !order.includes(id));
  const move = (i: number, by: number) => {
    const next = [...order];
    const [item] = next.splice(i, 1);
    next.splice(Math.max(0, Math.min(next.length, i + by)), 0, item);
    setOrder(next);
  };
  const goalNumber = Number(goal);
  const goalOk =
    Number.isInteger(goalNumber) && goalNumber >= 1 && goalNumber <= MAX_GOAL;
  return (
    <dialog
      ref={ref}
      className="sheet db-custom"
      aria-labelledby="db-custom-h"
      onClose={onClose}
    >
      <div className="sheet-head">
        <h2 id="db-custom-h" className="t-title">
          This page shows
        </h2>
        <IconButton icon="close" label="Close" tipSide="left" onClick={onClose} />
      </div>
      <div className="sheet-body">
        <ol className="db-order">
          {order.map((id, i) => (
            <li key={id}>
              <span className="t-heading">{CARDS[id].title}</span>
              <span className="db-order-tools">
                <IconButton
                  icon="up"
                  label={`Move ${CARDS[id].title} up`}
                  disabled={i === 0}
                  onClick={() => move(i, -1)}
                />
                <IconButton
                  icon="down"
                  label={`Move ${CARDS[id].title} down`}
                  disabled={i === order.length - 1}
                  onClick={() => move(i, 1)}
                />
                <IconButton
                  icon="minus"
                  label={`Hide ${CARDS[id].title}`}
                  tipSide="left"
                  onClick={() => setOrder(order.filter((x) => x !== id))}
                />
              </span>
            </li>
          ))}
        </ol>
        {hidden.length ? (
          <div className="db-hidden">
            <p className="t-label">Add</p>
            <ul>
              {hidden.map((id) => (
                <li key={id}>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => setOrder([...order, id])}
                  >
                    {CARDS[id].title}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        <label className="field">
          <span className="t-label">Goal: finish in the top</span>
          <input
            className="input"
            inputMode="numeric"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            aria-invalid={!goalOk}
          />
          {!goalOk ? (
            <span className="error-text">A whole number from 1 to {num(MAX_GOAL)}.</span>
          ) : null}
        </label>
        {error ? <p className="error-text">{error}</p> : null}
        <p className="gate-actions">
          <button
            type="button"
            className="btn"
            disabled={!goalOk || saving}
            onClick={() =>
              onSave({
                ...settings,
                layout: sameAs(order, DEFAULT_LAYOUT) ? "default" : order,
                goal: goalNumber,
              })
            }
          >
            {saving ? "Saving…" : "Save"}
          </button>
          <button
            type="button"
            className="btn btn-quiet"
            onClick={() => setOrder([...DEFAULT_LAYOUT])}
          >
            Use the default
          </button>
        </p>
      </div>
    </dialog>
  );
}

function sameAs(a: readonly CardId[], b: readonly CardId[]) {
  return a.length === b.length && a.every((x, i) => x === b[i]);
}

export function DashboardError({ children }: { children: ReactNode }) {
  return (
    <main id="main-content" tabIndex={-1}>
      <div className="wrap gate">
        <h1 className="t-display">Your dashboard</h1>
        {children}
        <a className="btn" href="/">
          Try again
        </a>
      </div>
    </main>
  );
}
