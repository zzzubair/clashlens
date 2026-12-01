import { Form, Link, useLoaderData, useNavigation } from "react-router";
import type { DiscordAlertsLoaderData } from "../routes/account.discord-alerts";
import type { AttackAlertPlayer, AttackAlerts, UndeliveredReason } from "../lib/discord";
import { PageHead } from "../ui/page-head";
import { Notice } from "../ui/parts";

export { loader, action } from "./data/discord-alerts.server";

export function meta() {
  return [{ title: "Discord alerts · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

const PAGE = "/account/discord-alerts";
type Kind = "attack" | "summary" | "dark";
const INTENTS = {
  attack: "attack-alert",
  summary: "day-summary",
  dark: "dark-picture",
} as const;
const NAMES = {
  attack: "Attack alerts",
  summary: "Daily summary",
  dark: "Dark picture",
} as const;
const MISSED: Record<UndeliveredReason, string> = {
  no_shared_server:
    "The Clash Lens bot is not in your Discord, so Discord blocked the message. Reconnect Discord to add it.",
  dms_closed:
    "Your Discord privacy settings block messages from the bot. Check you have not blocked it, then reconnect Discord.",
  unknown_user:
    "Discord could not find the connected account. Disconnect Discord in Settings and connect it again.",
  other: "Discord refused the message. Reconnect Discord to try again.",
  unreachable:
    "Clash Lens could not get it to Discord in time and stopped trying. The next attack sends a new message.",
};

const nameAndTag = (p: { name: string | null; tag: string }) =>
  p.name === null ? p.tag : `${p.name} ${p.tag}`;

export default function DiscordAlertsPage() {
  const data = useLoaderData() as DiscordAlertsLoaderData;
  return (
    <main id="main-content" tabIndex={-1}>
      <PageHead
        title="Discord alerts"
        lede="A Discord message for each attack on you, and a summary at Reset."
        back={{ to: "/account", label: "Your profile" }}
      >
        {data.saved ? (
          <SavedNote saved={data.saved} alerts={data.alerts} />
        ) : data.justConnected ? (
          <p className="saved-line" role="status">
            Discord connected.
          </p>
        ) : null}
      </PageHead>
      <div className="wrap form-page">
        {data.error ? (
          <Notice tone="bad">
            Discord alerts could not be loaded. <a href={PAGE}>Try again</a>
          </Notice>
        ) : data.connected ? (
          <Rows alerts={data.alerts} idempotencyKey={data.idempotencyKey} />
        ) : (
          <div className="empty">
            <p className="t-title">Connect Discord first</p>
            <p className="lede">
              Sign in with Discord and add the Clash Lens bot, then you come back here.
            </p>
            <Connect
              idempotencyKey={data.idempotencyKey}
              label="Connect Discord"
              primary
            />
          </div>
        )}
      </div>
    </main>
  );
}

function SavedNote({
  saved,
  alerts,
}: {
  saved: NonNullable<DiscordAlertsLoaderData["saved"]>;
  alerts: AttackAlerts | null;
}) {
  if (saved.outcome === "failed")
    return (
      <p className="saved-line" role="alert">
        Not saved. Try again.
      </p>
    );
  const p = alerts?.players.find((one) => one.tag === saved.tag);
  return (
    <p className="saved-line" role="status">
      {NAMES[saved.kind]} {saved.outcome}
      {p ? ` for ${p.name ?? p.tag}` : ""}.
      {saved.outcome === "on" && saved.kind === "attack"
        ? " The bot is sending you a test message now. No message? Reload this page."
        : null}
    </p>
  );
}

function Connect({
  idempotencyKey,
  label,
  primary = false,
}: {
  idempotencyKey: string;
  label: string;
  primary?: boolean;
}) {
  const going = useNavigation().formData?.get("intent") === "connect-discord";
  return (
    <Form method="post">
      <input type="hidden" name="intent" value="connect-discord" />
      <input type="hidden" name="idempotencyKey" value={idempotencyKey} />
      <button type="submit" className={primary ? "btn btn-sky" : "btn"} disabled={going}>
        {going ? "Opening Discord…" : label}
      </button>
    </Form>
  );
}

function Rows({
  alerts,
  idempotencyKey,
}: {
  alerts: AttackAlerts | null;
  idempotencyKey: string;
}) {
  if (!alerts)
    return (
      <Notice tone="bad">
        Your alerts could not be loaded. <a href={PAGE}>Try again</a>
      </Notice>
    );
  if (alerts.players.length === 0)
    return (
      <div className="empty">
        <p className="t-title">Link a player to get alerts</p>
        <Link
          className="btn btn-sky"
          to={`/account/verify-player?return=${encodeURIComponent(PAGE)}`}
        >
          Link player
        </Link>
      </div>
    );
  const missed = alerts.undelivered;
  const missedPlayer = alerts.players.find((p) => p.tag === missed?.tag);
  return (
    <>
      {missed ? (
        <div className="notice bad da-missed" role="alert">
          <b>
            A Discord message about {missedPlayer ? nameAndTag(missedPlayer) : missed.tag}{" "}
            was not delivered.
          </b>
          <span>{MISSED[missed.reason]}</span>
          {missed.reason === "unreachable" ? null : (
            <Connect idempotencyKey={idempotencyKey} label="Reconnect Discord" />
          )}
        </div>
      ) : null}
      <section className="set-group" aria-labelledby="da-players">
        <h2 id="da-players" className="t-title">
          Your players
        </h2>
        {alerts.players.map((p) => (
          <div key={p.tag} className="set-row stack">
            <div>
              <span className="t-heading">{p.name ?? p.tag}</span>
              <span className="t-small">{p.tag}</span>
            </div>
            <div className="set-ctl da-ctl">
              <Toggle
                player={p}
                kind="attack"
                saved={p.on}
                idempotencyKey={idempotencyKey}
              />
              <Toggle
                player={p}
                kind="summary"
                saved={p.summaryOn}
                idempotencyKey={idempotencyKey}
              />
            </div>
          </div>
        ))}
      </section>
      <section className="set-group da-pic" aria-labelledby="da-picture">
        <div className="set-row stack">
          <div>
            <h2 id="da-picture" className="t-title">
              Alert picture
            </h2>
            <span className="t-small">
              Each attack alert and /stats end with this picture of your day.
            </span>
          </div>
          <div className="set-ctl">
            <Toggle
              player={null}
              kind="dark"
              saved={alerts.darkPicture}
              idempotencyKey={idempotencyKey}
            />
          </div>
        </div>
        <img
          src={`/images/attack-alert-${alerts.darkPicture ? "dark" : "light"}.webp`}
          alt="An attack alert's picture: the Legend day's trophies and rank since the Reset, then each attack and defense."
          width={1200}
          height={860}
          loading="lazy"
          decoding="async"
        />
      </section>
    </>
  );
}

/** Saves as soon as it is flipped; while saving it already shows where it is going. */
function Toggle({
  player,
  kind,
  saved,
  idempotencyKey,
}: {
  player: AttackAlertPlayer | null;
  kind: Kind;
  saved: boolean;
  idempotencyKey: string;
}) {
  const intent = INTENTS[kind];
  const nav = useNavigation();
  const busy = nav.state !== "idle";
  const sent = nav.formData;
  const flipping =
    sent?.get("intent") === intent && (player === null || sent.get("tag") === player.tag);
  const on = flipping ? sent.get("on") === "on" : saved;
  return (
    <Form method="post" preventScrollReset replace>
      <input type="hidden" name="intent" value={intent} />
      <input type="hidden" name="idempotencyKey" value={idempotencyKey} />
      {player ? <input type="hidden" name="tag" value={player.tag} /> : null}
      <input type="hidden" name="on" value={saved ? "off" : "on"} />
      <button
        type="submit"
        role="switch"
        aria-checked={on}
        aria-disabled={busy || undefined}
        aria-label={player ? `${NAMES[kind]} for ${nameAndTag(player)}` : NAMES[kind]}
        className="toggle"
        onClick={(e) => {
          if (busy) e.preventDefault();
        }}
      >
        <i aria-hidden="true" />
        {NAMES[kind]}
      </button>
    </Form>
  );
}
