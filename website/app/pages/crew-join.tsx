import { useEffect, useState } from "react";
import { Form, Link, useActionData, useLoaderData } from "react-router";
import type { JoinActionData, JoinLoaderData } from "../routes/crews.join.$code";
import { joiningCount, MAX_CREWS, type InviteAccount } from "../lib/crew-contracts";
import { usePendingForm } from "../lib/pending-form";
import { Sky } from "../ui/sky";
import { AccountButtons } from "../ui/gate";
import { Crest } from "../ui/crew";
import { dayDate, Notice, num } from "../ui/parts";
import "./crews.css";

export { loader, action } from "./data/crew-join.server";

export function meta() {
  return [{ title: "Crew invite · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

const WHY_NOT: Record<InviteAccount["eligibility"], string | null> = {
  ok: null,
  not_in_legend: "Not in Legend League",
  already_in_crew: "Already in this crew",
  unchecked: "Not checked yet",
};

export default function JoinCrewPage() {
  const { code, invite, signedIn, idempotencyKey, error } =
    useLoaderData() as JoinLoaderData;
  const answer = useActionData<JoinActionData>();
  if (error || !invite || invite.state === "invalid")
    return (
      <main id="main-content" tabIndex={-1}>
        <div className="wrap gate">
          <h1 className="t-display">
            {error ? "Crew invite" : "This invite link does not work"}
          </h1>
          {error ? (
            <Notice tone="bad">
              {error.error.message} <a href={`/crews/join/${code}`}>Try again</a>
            </Notice>
          ) : (
            <>
              <p className="lede">
                Check you copied all of it, or ask the crew for a new link.
              </p>
              <Link className="btn btn-sky" to="/leaderboards/tracked?view=live&page=1">
                See Rankings
              </Link>
            </>
          )}
        </div>
      </main>
    );
  const look = (
    <Link className="link-btn" to={`/crews/${invite.crewId}`}>
      Look inside {invite.name}
    </Link>
  );
  if (invite.state === "ended")
    return (
      <main id="main-content" tabIndex={-1}>
        <div className="wrap gate">
          <h1 className="t-display">This invite to {invite.name} has ended</h1>
          <p className="lede">Ask someone in the crew for a new link.</p>
          {look}
        </div>
      </main>
    );
  const open = Math.max(0, invite.size - invite.used);
  const linkPlayer = `/account/verify-player?return=/crews/join/${code}`;
  return (
    <main id="main-content" tabIndex={-1}>
      <Sky>
        <div className="wrap cw-head">
          <div className="cw-id">
            <Crest name={invite.name} size={72} />
            <div>
              <p className="t-heading">
                {invite.inCrew ? "Your crew" : "You are invited to"}
              </p>
              <h1 className="t-display">{invite.name}</h1>
              <p className="cw-meta">
                {invite.ownerName ? <span>Run by {invite.ownerName}</span> : null}
                <span>
                  {invite.used} of {invite.size} places
                </span>
                <span>Link works until {dayDate(invite.expiresAt)}</span>
              </p>
            </div>
          </div>
        </div>
      </Sky>
      <div className="wrap form-page">
        {invite.inCrew ? (
          <div>
            <Link className="btn btn-sky" to={`/crews/${invite.crewId}`}>
              Open crew
            </Link>
          </div>
        ) : null}
        {invite.state === "full" ? (
          <div className="empty">
            <p className="t-title">{invite.name} is full</p>
            <p className="lede">Ask the owner to add places.</p>
            {signedIn ? null : look}
          </div>
        ) : !signedIn ? (
          <section className="empty" aria-label="Account needed">
            <p className="t-title">Joining takes a free Clash Lens account</p>
            <AccountButtons returnPath={`/crews/join/${code}`} />
            {look}
          </section>
        ) : invite.state === "limit" ? (
          <div className="empty">
            <p className="t-title">You are in {MAX_CREWS} crews, the most allowed</p>
            <Link className="btn" to="/crews">
              See my crews
            </Link>
          </div>
        ) : invite.accounts.length === 0 ? (
          <div className="empty">
            <p className="t-title">Link a Clash player to join</p>
            <Link className="btn btn-sky" to={linkPlayer}>
              Link player
            </Link>
          </div>
        ) : invite.inCrew &&
          invite.accounts.every((a) => a.eligibility !== "ok") ? null : (
          <JoinForm
            accounts={invite.accounts}
            open={open}
            idempotencyKey={answer?.idempotencyKey ?? idempotencyKey}
            answer={answer}
            linkPlayer={linkPlayer}
          />
        )}
      </div>
    </main>
  );
}

function JoinForm({
  accounts,
  open,
  idempotencyKey,
  answer,
  linkPlayer,
}: {
  accounts: InviteAccount[];
  open: number;
  idempotencyKey: string;
  answer: JoinActionData | undefined;
  linkPlayer: string;
}) {
  const joining = usePendingForm() !== undefined;
  const joinable = accounts.filter((a) => a.eligibility === "ok");
  const [picked, setPicked] = useState<string[]>(() =>
    answer ? answer.tags : joinable.length > 0 && open > 0 ? [joinable[0]!.tag] : [],
  );
  const [hydrated, setHydrated] = useState(false);
  useEffect(() => setHydrated(true), []);
  const count = joiningCount(accounts, picked);
  const tooMany = count > open;
  const error = answer?.error;
  return (
    <Form method="post" className="cf" replace>
      <input type="hidden" name="idempotencyKey" value={idempotencyKey} />
      {error ? (
        <Notice tone="bad">
          {typeof error === "string" ? error : error.error.message}
        </Notice>
      ) : null}
      <fieldset className="field">
        <legend className="t-heading">Which of your players join?</legend>
        <span className="t-small">
          {open} {open === 1 ? "place" : "places"} open
        </span>
        <ul className="cf-pick">
          {accounts.map((a) => {
            const why = WHY_NOT[a.eligibility];
            return (
              <li key={a.tag}>
                <label className="cf-acct" data-off={why === null ? undefined : ""}>
                  <input
                    type="checkbox"
                    name={`join:${a.tag}`}
                    disabled={why !== null}
                    checked={why === null && picked.includes(a.tag)}
                    onChange={(e) => {
                      const on = e.currentTarget.checked;
                      setPicked((now) =>
                        on ? [...now, a.tag] : now.filter((t) => t !== a.tag),
                      );
                    }}
                  />
                  <span className="cf-who">
                    <b>{a.name ?? a.tag}</b>
                    <span className="t-small">
                      {why === null ? a.tag : `${a.tag} · ${why}`}
                    </span>
                  </span>
                  {why === null && a.trophies !== null ? (
                    <span className="t-num">{num(a.trophies)}</span>
                  ) : null}
                </label>
              </li>
            );
          })}
        </ul>
      </fieldset>
      <div className="cf-go">
        <button
          type="submit"
          className="btn btn-sky"
          disabled={(hydrated && (count === 0 || tooMany)) || joining}
        >
          {joining
            ? "Joining…"
            : !hydrated
              ? "Join with the picked players"
              : count === 0
                ? "Pick at least one player"
                : tooMany
                  ? `Pick at most ${open}`
                  : `Join with ${count} ${count === 1 ? "player" : "players"}`}
        </button>
        <Link className="link-btn" to={linkPlayer}>
          Link another player
        </Link>
      </div>
    </Form>
  );
}
