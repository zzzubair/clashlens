import { useEffect, useRef, useState } from "react";
import {
  Form,
  Link,
  useFetcher,
  useLocation,
  useSearchParams,
  type To,
} from "react-router";
import type { WebsiteErrorResponse } from "../lib/contracts";
import {
  BOARDS,
  boardDescription,
  formatAverage,
  PERIOD_LABELS,
  PERIODS,
  type Board,
  type BoardKey,
  type BoardRow,
  type CrewPeriod,
  type CrewRole,
  type InviteLink,
} from "../lib/crew-contracts";
import { canonicalPlayerPath } from "../lib/player-tag";
import { IconButton, Notice, num } from "./parts";
import { Icon, type IconName } from "./icons";
import { usePendingForm } from "../lib/pending-form";

export const DEFENSE_BOARDS = ["best_defenders", "worst_defenders"] as const;

export function boardTitle(board: BoardKey) {
  return board === "top" ? "At last Reset" : BOARDS[board].title;
}
export function boardCaption(board: BoardKey, period: CrewPeriod) {
  return board === "top"
    ? "Trophies when this Legend day began"
    : boardDescription(board, period);
}
export function emptyBoardText(board: BoardKey, period: CrewPeriod, dayNumber: number) {
  if (board === "live") return "Nobody on the Live leaderboard yet";
  if (board === "top")
    return dayNumber === 1 ? "No finished day yet" : "No Reset reading yet";
  const battles = board === "attackers" || board === "streaks" ? "attacks" : "defenses";
  if (period === "today") return `No ${battles} yet today`;
  if (dayNumber === 1 && board !== "streaks") return "No finished day yet";
  return `No Legend ${battles} in this period`;
}
export function crewCount(used: number, clashers: number | null) {
  const accounts = `${used} ${used === 1 ? "account" : "accounts"}`;
  return clashers === null
    ? accounts
    : `${accounts}, ${clashers} ${clashers === 1 ? "Clasher" : "Clashers"}`;
}
export function crewSearch(period: CrewPeriod, board?: BoardKey) {
  const params = new URLSearchParams();
  if (board !== undefined && board !== "live") params.set("board", BOARDS[board].slug);
  if (period !== "season") params.set("period", period);
  const s = params.toString();
  return s === "" ? "" : `?${s}`;
}
export const roleWord = (role: CrewRole | null) =>
  role === "owner" ? "Owner" : role === "admin" ? "Admin" : null;

/** Each Live account's trophies won or lost since the Reset, when known. */
export function sinceReset(live: BoardRow[]) {
  return new Map(
    live.flatMap((r) =>
      r.kind === "trophies" && r.todayChange !== null
        ? [[r.tag, r.todayChange] as const]
        : [],
    ),
  );
}

export function PeriodSwitch({
  period,
  board,
}: {
  period: CrewPeriod;
  board?: BoardKey;
}) {
  return (
    <nav aria-label="Period" className="switch">
      {PERIODS.map((p) => (
        <Link
          key={p}
          aria-current={p === period ? "page" : undefined}
          to={{ search: crewSearch(p, board) }}
          preventScrollReset
        >
          {PERIOD_LABELS[p]}
        </Link>
      ))}
    </nav>
  );
}

export function DefenseSwitch({
  board,
  to,
}: {
  board: BoardKey;
  to: (b: BoardKey) => To;
}) {
  return (
    <nav aria-label="Defense order" className="switch">
      {DEFENSE_BOARDS.map((k) => (
        <Link
          key={k}
          aria-current={k === board ? "page" : undefined}
          to={to(k)}
          replace
          preventScrollReset
        >
          {k === "best_defenders" ? "Best" : "Worst"}
          <span className="sr"> defenders</span>
        </Link>
      ))}
    </nav>
  );
}

/** Ranked rows, each opening the player's page; the top three in gold. */
export function BoardList({
  rows,
  board,
  period,
  backLabel,
  limit,
  today,
}: {
  rows: BoardRow[];
  board: BoardKey;
  period: CrewPeriod;
  backLabel: string;
  limit?: number;
  today?: Map<string, number>;
}) {
  const location = useLocation();
  const back = {
    back: { to: `${location.pathname}${location.search}`, label: backLabel },
  };
  const lead = rows[0]?.kind === "trophies" ? rows[0].trophies : null;
  // Trophy boards draw each row's rail to the leader, from under the last shown.
  const shown = rows.slice(0, limit);
  const totals = shown.flatMap((r) => (r.kind === "trophies" ? [r.trophies] : []));
  const low = totals.length ? Math.min(...totals) : 0;
  const floor = lead === null ? 0 : low - Math.max(6, (lead - low) * 0.25);
  const rail =
    lead !== null && totals.length > 1
      ? (t: number) => ((t - floor) / Math.max(1, lead - floor)) * 100
      : null;
  return (
    <ol className="cb-rows">
      {rows.slice(0, limit).map((r, i) => {
        const t = today?.get(r.tag);
        return (
          <li key={r.tag} className={r.you ? "is-you" : undefined}>
            <Link className="cb-row" to={canonicalPlayerPath(r.tag)} state={back}>
              <span className="cb-rank t-num">
                {i < 3 && board !== "worst_defenders" ? (
                  <span className={`plate p${i + 1}`}>{i + 1}</span>
                ) : (
                  i + 1
                )}
              </span>
              <span className="cb-who">
                <b className="ellipsis">{r.name ?? r.tag}</b>
                {r.name ? <span className="sr">{r.tag}</span> : null}
                {lead !== null && r.kind === "trophies" && lead > r.trophies ? (
                  <span className="t-small">{num(lead - r.trophies)} behind</span>
                ) : null}
                {lead !== null && r.kind === "trophies" && rail ? (
                  <span className="mini-rail cb-rail" aria-hidden="true">
                    <i style={{ width: `${rail(r.trophies)}%` }} />
                  </span>
                ) : null}
                {r.kind === "average" ? (
                  <span className="t-small">
                    {period === "today"
                      ? ""
                      : `${r.days} ${r.days === 1 ? "day" : "days"}, `}
                    {r.battles} {board === "attackers" ? "attack" : "defense"}
                    {r.battles === 1 ? "" : "s"}
                  </span>
                ) : null}
              </span>
              <span className="cb-val">
                {r.kind === "trophies" ? (
                  <>
                    <span className="t-num">{num(r.trophies)}</span>
                    {t === undefined ? null : (
                      <span className={`t-small ${t > 0 ? "up" : t < 0 ? "down" : ""}`}>
                        {t > 0 ? "+" : t < 0 ? "−" : ""}
                        {num(Math.abs(t))} today
                      </span>
                    )}
                  </>
                ) : r.kind === "streak" ? (
                  <>
                    <span className="t-num">{r.best}</span>
                    {r.going ? <span className="t-small up">still going</span> : null}
                  </>
                ) : (
                  <span className={`t-num ${board === "attackers" ? "up" : "down"}`}>
                    {formatAverage(r, board, period)}
                  </span>
                )}
              </span>
            </Link>
          </li>
        );
      })}
    </ol>
  );
}

/** The crew's Legend day so far: its total since the Reset and how many accounts are up, level and down. */
export function CrewDay({ live }: { live: Board }) {
  const moves = [...sinceReset(live.rows).values()];
  if (moves.length === 0) return null;
  const accounts =
    live.rows.filter((r) => r.kind === "trophies").length +
    live.missing.filter((a) => a.reason !== "not_in_legend" && a.reason !== "not_found")
      .length;
  const unknown = accounts - moves.length;
  const up = moves.filter((m) => m > 0).length;
  const down = moves.filter((m) => m < 0).length;
  const level = moves.length - up - down;
  const total = moves.reduce((s, m) => s + m, 0);
  return (
    <section className="cday" aria-labelledby="cday-h">
      <h2 id="cday-h" className="t-label">
        Since the last Reset{unknown ? `, ${moves.length} of ${accounts} accounts` : ""}
      </h2>
      <p className="cday-total t-num">
        {total > 0 ? "+" : total < 0 ? "−" : ""}
        {num(Math.abs(total))}
        <span className="sr"> trophies</span>
      </p>
      <p className="cday-split">
        <span className="cday-bar" aria-hidden="true">
          {up ? <i className="up" style={{ flexGrow: up }} /> : null}
          {level ? <i className="level" style={{ flexGrow: level }} /> : null}
          {down ? <i className="down" style={{ flexGrow: down }} /> : null}
        </span>
        <span className="t-small">
          <b className="up">{up} up</b>
          {level ? `, ${level} level` : ""}, <b className="down">{down} down</b>
          {unknown ? `, ${unknown} unknown` : ""}
        </span>
      </p>
    </section>
  );
}

interface InviteAnswer {
  idempotencyKey: string;
  error: string | WebsiteErrorResponse | null;
  invite: InviteLink | null;
}

/** Invite: makes or reuses the Clasher's link and shows it in a sheet with Copy and Share. */
export function CrewInvite({
  crewName,
  canEdit,
  idempotencyKey,
  answer,
}: {
  crewName: string;
  canEdit: boolean;
  idempotencyKey: string;
  answer: InviteAnswer | null;
}) {
  const fetcher = useFetcher<InviteAnswer>();
  const [params] = useSearchParams();
  const [dismissed, setDismissed] = useState(false);
  const shown = fetcher.data ?? answer;
  const key = shown?.idempotencyKey ?? idempotencyKey;
  const busy = fetcher.state === "submitting";
  const asked = useRef(false);
  useEffect(() => {
    if (asked.current || params.get("invite") !== "1") return;
    asked.current = true;
    void fetcher.submit({ intent: "invite", idempotencyKey: key }, { method: "post" });
  }, [fetcher, key, params]);
  return (
    <>
      <fetcher.Form method="post" onSubmit={() => setDismissed(false)}>
        <input type="hidden" name="intent" value="invite" />
        <input type="hidden" name="idempotencyKey" value={key} />
        <button type="submit" className="btn" disabled={busy}>
          {busy ? "Getting link…" : "Invite"}
        </button>
      </fetcher.Form>
      {shown && !dismissed ? (
        <Sheet label={`Invite to ${crewName}`} onClose={() => setDismissed(true)}>
          {shown.invite ? (
            <InviteBody invite={shown.invite} />
          ) : (
            <p className="error-text" role="alert">
              {typeof shown.error === "string"
                ? shown.error
                : (shown.error?.error.message ?? "Something went wrong.")}
            </p>
          )}
          {shown.invite ? (
            <fetcher.Form method="post" className="ci-new">
              <input type="hidden" name="intent" value="invite" />
              <input type="hidden" name="new" value="1" />
              <input type="hidden" name="idempotencyKey" value={key} />
              <p className="t-small">
                Your current link keeps working.
                {canEdit ? " Turn links off in Edit." : ""}
              </p>
              <button type="submit" className="btn btn-sm btn-quiet" disabled={busy}>
                {busy ? "Making link…" : "Make another link"}
              </button>
            </fetcher.Form>
          ) : null}
        </Sheet>
      ) : null}
    </>
  );
}

function InviteBody({ invite }: { invite: InviteLink }) {
  const [copied, setCopied] = useState(false);
  const [canShare, setCanShare] = useState(false);
  useEffect(() => setCanShare(typeof navigator.share === "function"), []);
  useEffect(() => setCopied(false), [invite.link]);
  const until = new Date(invite.expiresAt).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
  return (
    <>
      <p className="ci-link">{invite.link}</p>
      <p className="gate-actions">
        <button
          type="button"
          className="btn btn-sky"
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(invite.link);
              setCopied(true);
            } catch {
              setCopied(false);
            }
          }}
        >
          {copied ? "Copied" : "Copy link"}
        </button>
        {canShare ? (
          <button
            type="button"
            className="btn"
            onClick={() => navigator.share({ url: invite.link }).catch(() => undefined)}
          >
            Share
          </button>
        ) : null}
      </p>
      <p className="t-small">
        Works until {until}, {invite.openPlaces}{" "}
        {invite.openPlaces === 1 ? "place" : "places"} open
      </p>
    </>
  );
}

/** A sheet over the page; it shows in place until the page's JavaScript runs. */
export function Sheet({
  label,
  onClose,
  children,
}: {
  label: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const reopening = useRef(false);
  // Shown in place for the first paint; once JavaScript runs it becomes a modal.
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (d.open) {
      reopening.current = true;
      d.close();
    }
    d.showModal();
  }, []);
  return (
    <dialog
      ref={ref}
      className="sheet"
      aria-label={label}
      onClose={() => {
        if (reopening.current) reopening.current = false;
        else onClose();
      }}
      open
    >
      <div className="sheet-head">
        <h2 className="t-title">{label}</h2>
        <IconButton
          icon="close"
          label="Close"
          tipSide="left"
          onClick={() => ref.current?.close()}
        />
      </div>
      <div className="sheet-body">{children}</div>
    </dialog>
  );
}

/** What the last crew form did, or why it was refused. */
export function FormResult({
  result,
}: {
  result:
    { notice?: string | null; error?: string | WebsiteErrorResponse | null } | undefined;
}) {
  if (result?.notice)
    return (
      <p className="notice good" role="status">
        {result.notice}
      </p>
    );
  if (!result?.error) return null;
  return (
    <Notice tone="bad">
      {typeof result.error === "string" ? result.error : result.error.error.message}
    </Notice>
  );
}

/** Whether the page is sending a form whose fields include every one of these. */
export function useSubmitting(fields: Record<string, string>): boolean {
  const sent = usePendingForm();
  return (
    sent !== undefined &&
    Object.entries(fields).every(([name, value]) => sent.get(name) === value)
  );
}

/**
 * Ask before acting: the first press opens a short question with the real button.
 * A disclosure, so it works before the page's code has loaded. With `icon`, only the icon shows.
 */
export function Confirm({
  label,
  icon,
  question,
  confirm,
  intent,
  idempotencyKey,
  fields = {},
}: {
  label: string;
  icon?: IconName;
  question: React.ReactNode;
  confirm: string;
  intent: string;
  idempotencyKey: string;
  fields?: Record<string, string>;
}) {
  const busy = useSubmitting({ intent, idempotencyKey, ...fields });
  return (
    <details className="ask">
      {icon ? (
        <summary
          className="icon-btn"
          aria-label={label}
          data-tip={label}
          data-tip-side="left"
        >
          <Icon name={icon} />
        </summary>
      ) : (
        <summary className="btn btn-quiet">{label}</summary>
      )}
      <Form method="post" className="ask-body">
        <p>{question}</p>
        <input type="hidden" name="intent" value={intent} />
        <input type="hidden" name="idempotencyKey" value={idempotencyKey} />
        {Object.entries(fields).map(([name, value]) => (
          <input key={name} type="hidden" name={name} value={value} />
        ))}
        <button type="submit" className="btn btn-danger" disabled={busy}>
          {busy ? "Working…" : confirm}
        </button>
      </Form>
    </details>
  );
}
