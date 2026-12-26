import type { CSSProperties, ReactNode } from "react";

import type { LinkedPlayerCard } from "../lib/account-contracts";

const count = (value: number) => value.toLocaleString("en-US");

export function DashboardHero({
  player,
  dayOver,
  deck = true,
  children,
}: {
  player: LinkedPlayerCard;
  dayOver: boolean;
  deck?: boolean;
  children?: ReactNode;
}) {
  const name = player.name ?? player.tag;
  const tracking = player.state === "tracking";
  const trophies =
    tracking && player.trophies !== null && !player.seasonResetPending
      ? player.trophies
      : null;
  const rank = tracking ? player.rank : null;
  const net = tracking && !dayOver ? (player.today?.net ?? null) : null;
  return (
    <section className="lk-wrap da-hero" aria-labelledby="da-name">
      {children}
      <div className="da-who" data-land="horizon" data-plot="open">
        <img
          className="da-crest"
          src="/images/legend-league.webp"
          alt=""
          width="90"
          height="90"
        />
        <div>
          <h2
            id="da-name"
            style={{ "--chars": Math.max(4, Array.from(name).length) } as CSSProperties}
          >
            <bdi>{name}</bdi>
          </h2>
          <p>
            <span>{player.tag}</span>
            {player.clan ? <bdi>{player.clan}</bdi> : null}
          </p>
        </div>
      </div>
      {tracking && deck ? (
        <dl className="da-deck lk-sign" data-plot="open">
          <div>
            <dt>Trophies</dt>
            <dd className="da-deck-trophies">
              {trophies === null ? "–" : count(trophies)}
            </dd>
          </div>
          <div>
            <dt>Rank</dt>
            <dd>{rank === null ? "–" : `#${count(rank)}`}</dd>
          </div>
          <div>
            <dt>Net today</dt>
            <dd
              data-tone={net === null || net === 0 ? undefined : net > 0 ? "up" : "down"}
            >
              {net === null
                ? "–"
                : net > 0
                  ? `+${count(net)}`
                  : net < 0
                    ? `−${count(-net)}`
                    : "0"}
            </dd>
          </div>
        </dl>
      ) : null}
    </section>
  );
}
