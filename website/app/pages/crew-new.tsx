import { useRef } from "react";
import { Form, Link, useActionData, useLoaderData } from "react-router";
import type { NewCrewActionData, NewCrewLoaderData } from "./data/crew-new.server";
import { canJoin, type LinkedAccount } from "../lib/crew-contracts";
import { usePendingForm } from "../lib/pending-form";
import { PageHead } from "../ui/page-head";
import { Icon } from "../ui/icons";
import { Notice, num } from "../ui/parts";
import "./crews.css";

export { loader, action } from "./data/crew-new.server";

export function meta() {
  return [{ title: "Create a crew · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

const CANNOT_JOIN: Partial<Record<LinkedAccount["state"], string>> = {
  not_in_legend: "Not in Legend League",
  uncertain: "League not confirmed yet",
  not_found: "Not found in the game",
};
const LINK = "/account/verify-player?return=%2Fcrews%2Fnew";

export default function NewCrewPage() {
  const page = useLoaderData() as NewCrewLoaderData;
  const answer = useActionData<NewCrewActionData>();
  const size = useRef<HTMLInputElement>(null);
  const creating = usePendingForm() !== undefined;
  const { accounts, crewCount, capacity } = page;
  const errors = answer?.fieldErrors ?? {};
  const firstJoinable = accounts.find(canJoin)?.tag;
  const picked = (tag: string) =>
    answer ? answer.values.tags.includes(tag) : tag === firstJoinable;
  const limits = capacity?.limits;
  const step = (by: number) => {
    const input = size.current;
    if (!input || !limits) return;
    const now = Number(input.value) || limits.default_size;
    input.value = String(Math.min(limits.max_size, Math.max(limits.min_size, now + by)));
  };
  const general = answer?.generalError;
  return (
    <main id="main-content" tabIndex={-1}>
      <PageHead
        title="Create a crew"
        back={{ to: "/crews", label: "Crews" }}
        lede="Pick a name, how many places, and which of your accounts join first."
      />
      <div className="wrap form-page">
        {page.error ? <Notice tone="bad">{page.error.error.message}</Notice> : null}
        {typeof general === "string" ? (
          <Notice tone="bad">{general}</Notice>
        ) : general ? (
          <Notice tone="bad">{general.error.message}</Notice>
        ) : null}
        {page.error || !capacity || !limits ? null : crewCount >= capacity.maxCrews ? (
          <div className="empty">
            <p className="t-title">You are in {crewCount} crews, the most allowed</p>
            <Link className="btn" to="/crews">
              Back to crews
            </Link>
          </div>
        ) : accounts.length === 0 ? (
          <div className="empty">
            <p className="t-title">Link a Clash player first</p>
            <p className="lede">
              A crew is made of Legend League accounts, so you need one linked to start.
            </p>
            <Link className="btn btn-sky" to={LINK}>
              Link player
            </Link>
          </div>
        ) : (
          <Form method="post" className="cf" replace noValidate>
            <input
              type="hidden"
              name="idempotencyKey"
              value={answer?.idempotencyKey ?? page.idempotencyKey}
            />
            <div className="field">
              <label htmlFor="crew-name" className="t-heading">
                Crew name
              </label>
              <input
                id="crew-name"
                className="input"
                name="name"
                maxLength={80}
                autoComplete="off"
                required
                defaultValue={answer?.values.name ?? ""}
                aria-invalid={errors.name ? true : undefined}
                aria-describedby={errors.name ? "crew-name-error" : undefined}
              />
              {errors.name ? (
                <span id="crew-name-error" className="error-text" role="alert">
                  {errors.name}
                </span>
              ) : null}
            </div>
            <div className="field">
              <label htmlFor="crew-size" className="t-heading">
                Places
              </label>
              <div className="cf-step">
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="5 fewer places"
                  data-tip="5 fewer"
                  onClick={() => step(-5)}
                >
                  <Icon name="minus" />
                </button>
                <input
                  ref={size}
                  id="crew-size"
                  className="input t-num"
                  name="size"
                  type="number"
                  inputMode="numeric"
                  min={limits.min_size}
                  max={limits.max_size}
                  required
                  defaultValue={answer?.values.size ?? String(limits.default_size)}
                  aria-invalid={errors.size ? true : undefined}
                  aria-describedby={errors.size ? "crew-size-error" : "crew-size-help"}
                />
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="5 more places"
                  data-tip="5 more"
                  onClick={() => step(5)}
                >
                  <Icon name="plus" />
                </button>
              </div>
              {errors.size ? (
                <span id="crew-size-error" className="error-text" role="alert">
                  {errors.size}
                </span>
              ) : (
                <span id="crew-size-help" className="t-small">
                  One per Clash account, up to {limits.max_size}.
                </span>
              )}
            </div>
            <fieldset
              className="field"
              aria-describedby={errors.accounts ? "crew-accounts-error" : undefined}
            >
              <legend className="t-heading">Your accounts that join</legend>
              <ul className="cf-pick">
                {accounts.map((a) => {
                  const ok = canJoin(a);
                  return (
                    <li key={a.tag}>
                      <label className="cf-acct" data-off={ok ? undefined : ""}>
                        <input
                          type="checkbox"
                          name={`join:${a.tag}`}
                          disabled={!ok}
                          defaultChecked={ok && picked(a.tag)}
                        />
                        <span className="cf-who">
                          <b>{a.name ?? a.tag}</b>
                          <span className="t-small">
                            {ok ? a.tag : `${a.tag} · ${CANNOT_JOIN[a.state]}`}
                          </span>
                        </span>
                        {ok && a.trophies !== null ? (
                          <span className="t-num">{num(a.trophies)}</span>
                        ) : null}
                      </label>
                    </li>
                  );
                })}
              </ul>
              {errors.accounts ? (
                <span id="crew-accounts-error" className="error-text" role="alert">
                  {errors.accounts}
                </span>
              ) : firstJoinable === undefined ? (
                <span className="t-small">
                  None of your accounts is confirmed in Legend League yet.{" "}
                  <Link to={LINK}>Link another player</Link>
                </span>
              ) : null}
            </fieldset>
            <div>
              <button
                type="submit"
                className="btn btn-sky"
                disabled={creating || firstJoinable === undefined}
              >
                {creating ? "Creating crew…" : "Create crew"}
              </button>
            </div>
          </Form>
        )}
      </div>
    </main>
  );
}
