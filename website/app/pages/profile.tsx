import { Suspense } from "react";
import {
  Await,
  Link,
  useLoaderData,
  useLocation,
  useRouteLoaderData,
  useSearchParams,
} from "react-router";
import type { LinkedDay, UserLoaderData } from "./data/profile.server";
import type { LinkedPlayerCard } from "../lib/account-contracts";
import type { RootLoaderData } from "../lib/root-data";
import { LOOKUP_MESSAGES, lookupExplanation } from "../lib/player-lookup-text";
import { canonicalPlayerPath } from "../lib/player-tag";
import { Sky } from "../ui/sky";
import { Podium, TrophyStep } from "../ui/pixel";
import { Icon } from "../ui/icons";
import { Delta, Notice, num } from "../ui/parts";
import "./profile.css";

export { loader } from "./data/profile.server";

export function meta({ loaderData }: { loaderData?: UserLoaderData }) {
  const u = loaderData?.user;
  return [
    { title: u ? `${u.displayName} (@${u.username}) · Clash Lens` : "User · Clash Lens" },
  ];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

const NEXT: Record<string, string> = {
  "Discord not connected": "Connect",
  "Not set up": "Set up",
  Off: "Turn on",
};

export default function ProfilePage() {
  const data = useLoaderData() as UserLoaderData;
  const location = useLocation();
  const root = useRouteLoaderData<RootLoaderData>("root");
  const [params] = useSearchParams();
  const own = Boolean(data.user && root?.accountUsername === data.user.username);
  if (data.notFound || data.error || !data.user)
    return (
      <main id="main-content" tabIndex={-1}>
        <Sky>
          <div className="wrap ph">
            <h1 className="t-display">{data.notFound ? "User not found" : "Profile"}</h1>
          </div>
        </Sky>
        <div className="wrap gate-body">
          {data.notFound ? (
            <div className="empty">
              <p className="lede">No Clash Lens user exists at this address.</p>
            </div>
          ) : (
            <Notice tone="bad">
              The profile could not be loaded. <a href={location.pathname}>Try again</a>
            </Notice>
          )}
        </div>
      </main>
    );
  const user = data.user;
  const players = user.verifiedPlayers;
  const justLinked = players.find((p) => p.tag === params.get("linked"));
  const list = (days?: Record<string, LinkedDay>) => (
    <ul className="pf-players">
      {players.map((p) => (
        <li key={p.tag}>
          <Player
            p={p}
            day={days?.[p.tag]}
            backLabel={own ? "Your profile" : user.displayName}
          />
        </li>
      ))}
    </ul>
  );
  // The user's accounts stand on the horizon, highest first: one on a trophy
  // step, two or more on the podium.
  const ranked = players
    .filter((p) => p.state === "tracking" && p.trophies !== null && !p.seasonResetPending)
    .sort((a, b) => (b.trophies ?? 0) - (a.trophies ?? 0));
  const stand =
    ranked.length >= 2 ? (
      <Podium
        label={`${user.displayName}'s accounts by trophies`}
        places={ranked.slice(0, 3).map((p) => ({
          key: p.tag,
          to: canonicalPlayerPath(p.tag),
          title: p.name ?? p.tag,
          value: num(p.trophies),
          // Above each step, the account's global place, not its place among
          // this Clasher's own accounts.
          art: <b className="t-num">{p.rank === null ? "" : `#${num(p.rank)}`}</b>,
          note: p.rank === null ? (p.league ?? "") : undefined,
          label: `${p.name ?? p.tag}, ${num(p.trophies)} trophies${p.rank === null ? "" : `, place ${num(p.rank)}`}`,
        }))}
      />
    ) : ranked.length === 1 ? (
      <TrophyStep
        place={ranked[0].rank === null ? null : `#${num(ranked[0].rank)}`}
        value={num(ranked[0].trophies)}
      >
        <span>trophies</span>
      </TrophyStep>
    ) : null;
  return (
    <main id="main-content" tabIndex={-1} className="pf">
      <Sky hero={!!stand}>
        <div className={`wrap pf-head${stand ? " pf-stand" : ""}`}>
          {justLinked ? (
            <p className="t-heading" role="status">
              {justLinked.name ?? justLinked.tag} linked.
            </p>
          ) : null}
          <div className="pf-id">
            <div>
              <h1 className="t-display">{user.displayName}</h1>
              <p className="pf-sub">
                <span>@{user.username}</span>
                <span>
                  {players.length} Clash {players.length === 1 ? "player" : "players"}
                </span>
              </p>
            </div>
            {own ? (
              <Link
                className="icon-btn"
                to="/account/settings"
                aria-label="Edit your profile in Settings"
                data-tip="Edit profile"
                data-tip-side="left"
              >
                <Icon name="edit" />
              </Link>
            ) : null}
          </div>
          {stand}
        </div>
      </Sky>
      <div className="wrap pf-body">
        <section aria-labelledby="pf-players-h">
          <h2 id="pf-players-h" className="sr">
            Clash players
          </h2>
          {players.length === 0 ? (
            <div className="empty">
              <p className="t-title">
                {own ? "Link your Clash player" : "No Clash player linked yet"}
              </p>
              {own ? (
                <Link className="btn btn-sky" to="/account/verify-player">
                  Link player
                </Link>
              ) : null}
            </div>
          ) : data.days === undefined ? (
            list()
          ) : (
            <Suspense fallback={list()}>
              <Await resolve={data.days} errorElement={list()}>
                {(days) => list(days)}
              </Await>
            </Suspense>
          )}
        </section>
        {own ? (
          <section className="pf-tools" aria-labelledby="pf-tools-h">
            <h2 id="pf-tools-h" className="t-title">
              Your tools
            </h2>
            <ul>
              {[
                {
                  to: "/account/discord-alerts",
                  title: "Discord alerts",
                  text: "A ping when you are attacked",
                  status: data.owner?.alerts ?? null,
                },
                {
                  to: "/account/obs-overlay",
                  title: "Stream overlay",
                  text: "Live stats on your stream",
                  status: data.owner?.overlay ?? null,
                },
              ].map((t) => (
                <li key={t.to}>
                  <Link className="pf-tool" to={t.to}>
                    <span className="pf-tool-main">
                      <b>{t.title}</b>
                      <span className="t-small">{t.text}</span>
                    </span>
                    {t.status === null ? null : NEXT[t.status] ? (
                      <span className="btn btn-sm">{NEXT[t.status]}</span>
                    ) : (
                      <span
                        className={`t-label ${/^(On|Showing)\b/.test(t.status) ? "up" : ""}`}
                      >
                        {t.status}
                      </span>
                    )}
                  </Link>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
      </div>
    </main>
  );
}

function Player({
  p,
  day,
  backLabel,
}: {
  p: LinkedPlayerCard;
  day?: LinkedDay;
  backLabel: string;
}) {
  const location = useLocation();
  const back = {
    back: { to: `${location.pathname}${location.search}`, label: backLabel },
  };
  const note =
    p.state === "tracking" && p.reason === null
      ? null
      : ((p.state === "tracking" ? lookupExplanation(p.reason, p.name) : null) ??
        LOOKUP_MESSAGES[p.state]);
  const moved = p.rank !== null && day?.resetRank != null ? day.resetRank - p.rank : 0;
  const season = day?.season && day.season.today >= 2 ? day.season : null;
  return (
    <Link className="pf-player" to={canonicalPlayerPath(p.tag)} state={back}>
      <span className="pf-who">
        <b className="t-title">{p.name ?? p.tag}</b>
        <span className="t-small">
          {p.tag}
          {p.clan ? ` · ${p.clan}` : ""}
        </span>
      </span>
      <span className="pf-stats">
        <span className="stat">
          <span className="stat-k">Trophies</span>
          <span className="stat-v">{p.trophies === null ? "–" : num(p.trophies)}</span>
        </span>
        <span className="stat">
          <span className="stat-k">Place</span>
          <span className="stat-v">
            {p.rank === null ? (
              <span className="t-small">{p.league ?? "Unranked"}</span>
            ) : (
              `#${num(p.rank)}`
            )}
            {moved ? (
              <span className={`t-small pf-move ${moved > 0 ? "up" : "down"}`}>
                {moved > 0 ? "▲" : "▼"}
                {num(Math.abs(moved))}
                <span className="sr"> since the last Reset</span>
              </span>
            ) : null}
          </span>
        </span>
        <span className="stat">
          <span className="stat-k">Today</span>
          <span className="stat-v">
            {p.today?.net == null ? "–" : <Delta value={p.today.net} />}
          </span>
        </span>
      </span>
      {season ? <SeasonStrip season={season} /> : null}
      {note ? <span className="t-small pf-note">{note}</span> : null}
    </Link>
  );
}

/** The Season so far: one square a Legend day, green won, red lost, empty for no result. */
function SeasonStrip({ season }: { season: NonNullable<LinkedDay["season"]> }) {
  const byDay = new Map(season.days.map((d) => [d.day, d]));
  const won = season.days.filter((d) => (d.net ?? 0) > 0).length;
  const lost = season.days.filter((d) => (d.net ?? 0) < 0).length;
  return (
    <span
      className="pf-strip"
      role="img"
      aria-label={`Season so far: ${won} days up, ${lost} days down, of ${season.today - 1} finished`}
    >
      {Array.from({ length: season.dayCount }, (_, i) => {
        const d = byDay.get(i + 1);
        const cls =
          i + 1 >= season.today
            ? "future"
            : d?.net == null
              ? "none"
              : d.net > 0
                ? "up"
                : d.net < 0
                  ? "down"
                  : "none";
        return <i key={i} className={cls} />;
      })}
    </span>
  );
}
