import { Form, Link, useActionData, useLoaderData, useLocation } from "react-router";
import type { WebsiteErrorResponse } from "../lib/contracts";
import {
  canJoin,
  type Crew,
  type CrewMember,
  type CrewPlayer,
  type LinkedAccount,
} from "../lib/crew-contracts";
import { leftDate } from "../lib/left-legend";
import { canonicalPlayerPath } from "../lib/player-tag";
import { PageHead } from "../ui/page-head";
import { Notice, num } from "../ui/parts";
import {
  Confirm,
  Crest,
  crewCount,
  FormResult,
  roleWord,
  useSubmitting,
} from "../ui/crew";
import "./crews.css";

export { loader, action } from "./data/crew-members.server";

type Loaded = {
  crew: Crew | null;
  accounts: LinkedAccount[];
  error: WebsiteErrorResponse | null;
  idempotencyKey: string;
};
type Answer = {
  idempotencyKey: string;
  notice?: string | null;
  error?: string | WebsiteErrorResponse | null;
};

export function meta({ loaderData }: { loaderData?: Loaded }) {
  return [
    {
      title: loaderData?.crew
        ? `Members · ${loaderData.crew.name} · Clash Lens`
        : "Crew · Clash Lens",
    },
  ];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

export default function CrewMembersPage() {
  const { crew, accounts, error, idempotencyKey } = useLoaderData() as Loaded;
  const answer = useActionData() as Answer | undefined;
  if (!crew)
    return (
      <main id="main-content" tabIndex={-1}>
        <PageHead title="Crew unavailable" back={{ to: "/crews", label: "Crews" }} />
        <div className="wrap form-page">
          {error ? <Notice tone="bad">{error.error.message}</Notice> : null}
        </div>
      </main>
    );
  const key = answer?.idempotencyKey ?? idempotencyKey;
  const members = [...crew.members].sort((a, b) => Number(b.you) - Number(a.you));
  return (
    <main id="main-content" tabIndex={-1}>
      <PageHead
        title="Members"
        back={{ to: `/crews/${crew.crewId}`, label: crew.name }}
        lede={`${crewCount(crew.used, crew.members.length)} · ${crew.size - crew.used} places open`}
      />
      <div className="wrap form-page">
        <FormResult result={answer} />
        <ul className="mb-list">
          {members.map((m) => (
            <Member
              key={m.username}
              crew={crew}
              member={m}
              accounts={accounts}
              idempotencyKey={key}
            />
          ))}
        </ul>
      </div>
    </main>
  );
}

function Member({
  crew,
  member,
  accounts,
  idempotencyKey,
}: {
  crew: Crew;
  member: CrewMember;
  accounts: LinkedAccount[];
  idempotencyKey: string;
}) {
  const location = useLocation();
  const back = { back: { to: location.pathname, label: "Members" } };
  const role = crew.myRole;
  const canKick =
    !member.you && (role === "owner" || (role === "admin" && member.role === "member"));
  const count = member.players.length;
  const canRemove = member.you && !(member.role === "owner" && count === 1);
  const spare = spareAccounts(crew, member.players, accounts);
  return (
    <li className="mb">
      <div className="mb-top">
        <Crest name={member.displayName} size={44} />
        <span className="cf-who">
          <Link
            className="t-title"
            to={`/users/${encodeURIComponent(member.username)}`}
            state={back}
          >
            {member.displayName}
          </Link>
          <span className="t-small">
            @{member.username}
            {member.you ? " · you" : ""}
          </span>
        </span>
        {roleWord(member.role) ? (
          <span className="t-label">{roleWord(member.role)}</span>
        ) : null}
      </div>
      <ul className="mb-accts">
        {member.players.map((p) => (
          <li key={p.tag}>
            <span className="cf-who">
              <Link to={canonicalPlayerPath(p.tag)} state={back}>
                {p.name ?? p.tag}
              </Link>
              <span className="t-small">
                {p.tag}
                {status(p)}
              </span>
            </span>
            <span className="t-num">
              {p.trophies !== null && p.status !== "not_in_legend"
                ? num(p.trophies)
                : p.leftLegendI?.trophies != null
                  ? num(p.leftLegendI.trophies)
                  : ""}
            </span>
            {canRemove ? (
              <Confirm
                label={`Remove ${p.name ?? p.tag}`}
                icon="close"
                question={`${p.tag} leaves the crew${count === 1 ? ". It is your last account here, so you leave too." : "."}`}
                confirm={count === 1 ? "Remove and leave" : "Remove"}
                intent="remove"
                idempotencyKey={idempotencyKey}
                fields={{ tag: p.tag, own: "1" }}
              />
            ) : canKick ? (
              <Confirm
                label={`Kick ${p.name ?? p.tag}`}
                icon="close"
                question={`${p.tag} leaves the crew. ${count === 1 ? `It is ${member.displayName}'s only account here, so they leave too.` : `${member.displayName}'s other accounts stay.`}`}
                confirm="Kick"
                intent="remove"
                idempotencyKey={idempotencyKey}
                fields={{ tag: p.tag }}
              />
            ) : null}
          </li>
        ))}
      </ul>
      <div className="mb-acts">
        {member.you && spare.length > 0 ? (
          <AddAccounts
            open={crew.size - crew.used}
            spare={spare}
            idempotencyKey={idempotencyKey}
          />
        ) : null}
        {member.you && member.role !== "owner" ? (
          <Confirm
            label="Leave crew"
            question={`All your accounts leave ${crew.name}.`}
            confirm="Leave crew"
            intent="leave"
            idempotencyKey={idempotencyKey}
          />
        ) : null}
        {canKick && role === "owner" ? (
          <RoleForm member={member} idempotencyKey={idempotencyKey} />
        ) : null}
      </div>
    </li>
  );
}

function status(p: CrewPlayer) {
  if (p.status === "tracking") return null;
  return ` · ${p.leftLegendI ? `Left Legend I ${leftDate(p.leftLegendI)}` : p.status === "not_in_legend" ? "Not in Legend now" : "No Legend battles this Season"}`;
}

function spareAccounts(crew: Crew, mine: CrewPlayer[], accounts: LinkedAccount[]) {
  if (crew.used >= crew.size) return [];
  return accounts.filter((a) => canJoin(a) && !mine.some((p) => p.tag === a.tag));
}

function RoleForm({
  member,
  idempotencyKey,
}: {
  member: CrewMember;
  idempotencyKey: string;
}) {
  const intent = member.role === "admin" ? "demote" : "promote";
  const busy = useSubmitting({ intent, username: member.username, idempotencyKey });
  return (
    <Form method="post">
      <input type="hidden" name="intent" value={intent} />
      <input type="hidden" name="username" value={member.username} />
      <input type="hidden" name="idempotencyKey" value={idempotencyKey} />
      <button type="submit" className="btn btn-quiet" disabled={busy}>
        {busy ? "Saving…" : member.role === "admin" ? "Remove admin" : "Make admin"}
      </button>
    </Form>
  );
}

function AddAccounts({
  open,
  spare,
  idempotencyKey,
}: {
  open: number;
  spare: LinkedAccount[];
  idempotencyKey: string;
}) {
  const busy = useSubmitting({ intent: "add", idempotencyKey });
  return (
    <details className="ask">
      <summary className="btn btn-quiet">Add my accounts</summary>
      <Form method="post" className="ask-body">
        <fieldset className="field">
          <legend className="t-small">
            {open} {open === 1 ? "place" : "places"} open
          </legend>
          <ul className="cf-pick">
            {spare.map((a) => (
              <li key={a.tag}>
                <label className="cf-acct">
                  <input type="checkbox" name={`join:${a.tag}`} />
                  <span className="cf-who">
                    <b>{a.name ?? a.tag}</b>
                    <span className="t-small">{a.tag}</span>
                  </span>
                  {a.trophies !== null ? (
                    <span className="t-num">{num(a.trophies)}</span>
                  ) : null}
                </label>
              </li>
            ))}
          </ul>
        </fieldset>
        <input type="hidden" name="intent" value="add" />
        <input type="hidden" name="idempotencyKey" value={idempotencyKey} />
        <button type="submit" className="btn btn-sky" disabled={busy}>
          {busy ? "Adding…" : "Add"}
        </button>
      </Form>
    </details>
  );
}
