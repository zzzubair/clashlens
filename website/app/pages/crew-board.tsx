import { Link, useLoaderData, useLocation } from "react-router";
import {
  BOARDS,
  missingReason,
  NOW_BOARDS,
  type BoardKey,
  type CrewBoards,
  type CrewPeriod,
  type CrewView,
} from "../lib/crew-contracts";
import type { WebsiteErrorResponse } from "../lib/contracts";
import { canonicalPlayerPath } from "../lib/player-tag";
import { Sky } from "../ui/sky";
import { Notice } from "../ui/parts";
import {
  BoardList,
  boardCaption,
  boardTitle,
  crewSearch,
  DEFENSE_BOARDS,
  DefenseSwitch,
  emptyBoardText,
  PeriodSwitch,
  sinceReset,
} from "../ui/crew";
import "./crews.css";

export { loader } from "./data/crew-board.server";

export function headers() {
  return { "Cache-Control": "no-store" };
}

type Loaded = {
  crew: CrewView | null;
  boards: CrewBoards | null;
  board: BoardKey;
  period: CrewPeriod;
  error: WebsiteErrorResponse | null;
};

export function meta({ loaderData }: { loaderData?: Loaded }) {
  return [
    {
      title: loaderData?.crew
        ? `${boardTitle(loaderData.board)} · ${loaderData.crew.name} · Clash Lens`
        : "Crew · Clash Lens",
    },
  ];
}

export default function CrewBoardPage() {
  const { crew, boards, board, period, error } = useLoaderData() as Loaded;
  const location = useLocation();
  const title = boardTitle(board);
  if (crew === null || boards === null)
    return (
      <main id="main-content" tabIndex={-1}>
        <div className="wrap gate">
          <h1 className="t-display">{title}</h1>
          {error ? <Notice tone="bad">{error.error.message}</Notice> : null}
        </div>
      </main>
    );
  const { rows, missing } = boards.boards[board];
  const back = { back: { to: `${location.pathname}${location.search}`, label: title } };
  return (
    <main id="main-content" tabIndex={-1} className="cw">
      <Sky>
        <div className="wrap cw-head">
          <Link
            className="crumbs"
            to={`/crews/${crew.crewId}${period === "season" ? "" : `?period=${period}`}`}
          >
            {crew.name}
          </Link>
          <h1 className="t-display">{title}</h1>
          <p className="cw-meta">{boardCaption(board, period)}</p>
          {NOW_BOARDS.includes(board) ? null : (
            <div className="cw-switches">
              <PeriodSwitch period={period} />
              {DEFENSE_BOARDS.some((k) => k === board) ? (
                <DefenseSwitch
                  board={board}
                  to={(k) =>
                    `/crews/${crew.crewId}/boards/${BOARDS[k].slug}${crewSearch(period)}`
                  }
                />
              ) : null}
            </div>
          )}
        </div>
      </Sky>
      <div className="wrap cw-full">
        {rows.length ? (
          <BoardList
            rows={rows}
            board={board}
            period={period}
            backLabel={title}
            today={board === "live" ? sinceReset(boards.boards.live.rows) : undefined}
          />
        ) : (
          <p className="empty t-title">
            {emptyBoardText(board, period, boards.dayNumber)}
          </p>
        )}
        {missing.length ? (
          <section
            id="not-on-board"
            className="cw-missing"
            aria-labelledby="not-on-board-h"
          >
            <h2 id="not-on-board-h" className="t-title">
              Not on this board <span className="muted">{missing.length}</span>
            </h2>
            {[...groupByReason(missing)].map(([reason, accounts]) => (
              <div key={reason} className="cw-miss-group">
                <h3 className="t-label">{reason}</h3>
                <ul>
                  {accounts.map((a) => (
                    <li key={a.tag}>
                      <Link to={canonicalPlayerPath(a.tag)} state={back} title={a.tag}>
                        {a.name ?? a.tag}
                      </Link>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </section>
        ) : null}
      </div>
    </main>
  );
}

/** The accounts left off a board, under one heading per reason instead of the reason on every row. */
function groupByReason<T extends { reason: string }>(accounts: T[]) {
  const groups = new Map<string, T[]>();
  for (const a of accounts) {
    const k = missingReason(a.reason);
    groups.set(k, [...(groups.get(k) ?? []), a]);
  }
  return groups;
}
