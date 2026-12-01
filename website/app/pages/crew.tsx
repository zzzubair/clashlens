import type { ReactNode } from "react";
import {
  Link,
  useActionData,
  useLoaderData,
  useSearchParams,
  type ShouldRevalidateFunctionArgs,
} from "react-router";
import {
  BOARDS,
  boardFromSlug,
  NOW_BOARDS,
  type BoardKey,
  type CrewBoards,
  type CrewPeriod,
  type CrewView,
} from "../lib/crew-contracts";
import type { WebsiteErrorResponse } from "../lib/contracts";
import type { action as crewAction } from "./data/crew.server";
import { Sky } from "../ui/sky";
import { Podium } from "../ui/pixel";
import { Icon } from "../ui/icons";
import { Notice, num } from "../ui/parts";
import { canonicalPlayerPath } from "../lib/player-tag";
import {
  BoardList,
  boardCaption,
  boardTitle,
  CrewDay,
  CrewInvite,
  crewCount,
  crewSearch,
  DEFENSE_BOARDS,
  DefenseSwitch,
  emptyBoardText,
  PeriodSwitch,
  roleWord,
  sinceReset,
} from "../ui/crew";
import "./crews.css";

export { loader, action } from "./data/crew.server";

export function headers() {
  return { "Cache-Control": "no-store" };
}

/** Every board is already loaded, so picking another one reads nothing new. */
export function shouldRevalidate({
  currentUrl,
  nextUrl,
  formMethod,
  defaultShouldRevalidate,
}: ShouldRevalidateFunctionArgs) {
  const rest = (url: URL) => {
    const p = new URLSearchParams(url.search);
    p.delete("board");
    return `${url.pathname}?${p}`;
  };
  if (!formMethod && rest(currentUrl) === rest(nextUrl)) return false;
  return defaultShouldRevalidate;
}

type Loaded = {
  crew: CrewView | null;
  boards: CrewBoards | null;
  period: CrewPeriod;
  error: WebsiteErrorResponse | null;
  idempotencyKey: string;
};

export function meta({ loaderData }: { loaderData?: Loaded }) {
  return [
    {
      title: loaderData?.crew
        ? `${loaderData.crew.name} · Clash Lens`
        : "Crew · Clash Lens",
    },
  ];
}

const CARD_ROWS = 5;
const TABS: readonly { label: string; boards: readonly BoardKey[] }[] = [
  { label: "Live", boards: ["live"] },
  { label: "Reset", boards: ["top"] },
  { label: "Attack", boards: ["attackers"] },
  { label: "Defense", boards: DEFENSE_BOARDS },
  { label: "Streaks", boards: ["streaks"] },
];

export default function CrewPage() {
  const { crew, boards, period, error, idempotencyKey } = useLoaderData() as Loaded;
  const answer = useActionData<typeof crewAction>();
  const [params] = useSearchParams();
  const shown = boardFromSlug(params.get("board") ?? undefined) ?? "live";
  if (crew === null || boards === null)
    return (
      <main id="main-content" tabIndex={-1}>
        <div className="wrap gate">
          <h1 className="t-display">Crew unavailable</h1>
          {error ? <Notice tone="bad">{error.error.message}</Notice> : null}
        </div>
      </main>
    );
  const open = Math.max(0, crew.size - crew.used);
  const defense = shown === "worst_defenders" ? shown : "best_defenders";
  const card = (board: BoardKey, order?: ReactNode) => (
    <BoardCard
      key={board}
      board={board}
      current={board === shown}
      crew={crew}
      boards={boards}
      period={period}
      order={order}
    />
  );
  // The crew's top three right now stand on its horizon.
  const live = boards.boards.live.rows.flatMap((r) => (r.kind === "trophies" ? [r] : []));
  const podium =
    live.length >= 3
      ? live.slice(0, 3).map((r, i) => {
          const gap =
            i === 0 ? r.trophies - live[1].trophies : live[0].trophies - r.trophies;
          const note =
            gap === 0 ? "level" : i === 0 ? `leads by ${num(gap)}` : `${num(gap)} behind`;
          return {
            key: r.tag,
            to: canonicalPlayerPath(r.tag),
            title: r.name ?? r.tag,
            value: num(r.trophies),
            note,
            label: `${i + 1}. ${r.name ?? r.tag}, ${num(r.trophies)} trophies, ${note}`,
          };
        })
      : null;
  return (
    <main id="main-content" tabIndex={-1} className="cw">
      <Sky hero={!!podium}>
        <div className={`wrap cw-head${podium ? " cw-podium" : ""}`}>
          {params.get("saved") === "joined" && crew.myRole !== null ? (
            <p className="t-heading" role="status">
              You joined {crew.name}.
            </p>
          ) : null}
          <div className="cw-id">
            <div>
              <h1 className="t-display">{crew.name}</h1>
              <p className="cw-meta">
                <span>{crewCount(crew.used, crew.clashers)}</span>
                <span>
                  {crew.used} of {crew.size} places
                </span>
                {crew.myRole === null ? (
                  <span>By invite only</span>
                ) : roleWord(crew.myRole) ? (
                  <span>You are {roleWord(crew.myRole)!.toLowerCase()}</span>
                ) : null}
              </p>
            </div>
          </div>
          {crew.myRole === null ? null : (
            <div className="cw-tools">
              {open > 0 ? (
                <CrewInvite
                  crewName={crew.name}
                  canEdit={crew.myRole !== "member"}
                  idempotencyKey={idempotencyKey}
                  answer={answer ?? null}
                />
              ) : null}
              <Link
                className="icon-btn"
                to={`/crews/${crew.crewId}/members`}
                aria-label="Members"
                data-tip="Members"
              >
                <Icon name="users" />
              </Link>
              {crew.myRole === "member" ? null : (
                <Link
                  className="icon-btn"
                  to={`/crews/${crew.crewId}/settings`}
                  aria-label="Edit crew"
                  data-tip="Edit crew"
                  data-tip-side="left"
                >
                  <Icon name="settings" />
                </Link>
              )}
            </div>
          )}
          <CrewDay live={boards.boards.live} />
          {podium ? <Podium places={podium} label="Top 3 in the crew now" /> : null}
        </div>
      </Sky>

      <nav aria-label="Boards" className="switch cw-tabs">
        {TABS.map(({ label, boards: keys }) => {
          const current = keys.includes(shown);
          return (
            <Link
              key={label}
              to={{ search: crewSearch(period, current ? shown : keys[0]) }}
              aria-current={current ? "page" : undefined}
              replace
              preventScrollReset
            >
              {label}
            </Link>
          );
        })}
      </nav>

      <div className="wrap cw-boards">
        <h2 className="sr">Right now</h2>
        <div className="cw-now">
          {card("live")}
          {card("top")}
        </div>
        <div
          className="cw-period"
          data-current={NOW_BOARDS.includes(shown) ? undefined : ""}
        >
          <h2 className="t-title">Averages and streaks</h2>
          <PeriodSwitch period={period} board={shown} />
        </div>
        {(["attackers", defense, "streaks"] as const).every(
          (k) => boards.boards[k].rows.length === 0,
        ) ? (
          <p className="cb-empty cw-avg-empty">
            <b>{emptyBoardText("attackers", period, boards.dayNumber)}</b> Top attackers,
            best defenders and streaks fill in here.
          </p>
        ) : (
          <div className="cw-avg">
            {card("attackers")}
            {card(
              defense,
              <DefenseSwitch
                board={defense}
                to={(k) => ({ search: crewSearch(period, k) })}
              />,
            )}
            {card("streaks")}
          </div>
        )}
      </div>
    </main>
  );
}

function BoardCard({
  board,
  current,
  crew,
  boards,
  period,
  order,
}: {
  board: BoardKey;
  current: boolean;
  crew: CrewView;
  boards: CrewBoards;
  period: CrewPeriod;
  order?: ReactNode;
}) {
  const { rows, missing } = boards.boards[board];
  const fixed = NOW_BOARDS.includes(board);
  const path = `/crews/${crew.crewId}/boards/${BOARDS[board].slug}${fixed || period === "season" ? "" : `?period=${period}`}`;
  return (
    <section
      className="cb"
      aria-labelledby={`board-${board}`}
      data-current={current ? "" : undefined}
    >
      <div className="cb-head">
        <div>
          <h3 id={`board-${board}`} className="t-heading">
            <Link to={path} className="cb-open">
              {boardTitle(board)}
            </Link>
          </h3>
          <p className="t-small">{boardCaption(board, period)}</p>
        </div>
        {order}
      </div>
      {rows.length > 0 ? (
        <BoardList
          rows={rows}
          limit={CARD_ROWS}
          board={board}
          period={period}
          backLabel={crew.name}
          today={board === "live" ? sinceReset(boards.boards.live.rows) : undefined}
        />
      ) : (
        <p className="cb-empty">
          <b>{emptyBoardText(board, period, boards.dayNumber)}</b>
          {missing.length > 0 ? (
            <>
              {" "}
              <Link to={`${path}#not-on-board`}>See why</Link>
            </>
          ) : null}
        </p>
      )}
      {rows.length > CARD_ROWS || (missing.length > 0 && rows.length > 0) ? (
        <p className="cb-foot t-small">
          {rows.length > CARD_ROWS ? <Link to={path}>All {rows.length}</Link> : null}
          {missing.length > 0 && rows.length > 0 ? (
            <Link to={`${path}#not-on-board`}>{missing.length} not on this board</Link>
          ) : null}
        </p>
      ) : null}
    </section>
  );
}
