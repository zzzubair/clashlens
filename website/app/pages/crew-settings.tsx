import { useRef } from "react";
import { Form, useActionData, useLoaderData, useLocation } from "react-router";
import type { WebsiteErrorResponse } from "../lib/contracts";
import { MAX_CREW_SIZE, MIN_CREW_SIZE, type Crew } from "../lib/crew-contracts";
import { usePendingForm } from "../lib/pending-form";
import { PageHead } from "../ui/page-head";
import { Icon } from "../ui/icons";
import { dayDate, Notice } from "../ui/parts";
import { FormResult } from "../ui/crew";
import "./crews.css";

export { loader, action } from "./data/crew-settings.server";

type Loaded = {
  crew: Crew | null;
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
        ? `Edit ${loaderData.crew.name} · Clash Lens`
        : "Crew · Clash Lens",
    },
  ];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

export default function CrewSettingsPage() {
  const { crew, error, idempotencyKey } = useLoaderData() as Loaded;
  const answer = useActionData() as Answer | undefined;
  const location = useLocation();
  const size = useRef<HTMLInputElement>(null);
  const sent = usePendingForm();
  const busy = sent?.get("intent") ?? null;
  const busyInvite = sent?.get("invite") ?? null;
  if (!crew || crew.myRole === "member")
    return (
      <main id="main-content" tabIndex={-1}>
        <PageHead
          title={crew ? "Edit crew" : "Crew unavailable"}
          back={
            crew
              ? { to: `/crews/${crew.crewId}`, label: crew.name }
              : { to: "/crews", label: "Crews" }
          }
        />
        <div className="wrap form-page">
          {crew ? (
            <Notice>Only the owner and admins can change crew settings.</Notice>
          ) : (
            <Notice tone="bad">
              {error?.error.message ?? "This crew could not be loaded."}{" "}
              <a href={location.pathname}>Try again</a>
            </Notice>
          )}
        </div>
      </main>
    );
  const key = answer?.idempotencyKey ?? idempotencyKey;
  const smallest = Math.max(MIN_CREW_SIZE, crew.used);
  const step = (by: number) => {
    const input = size.current;
    if (!input) return;
    input.value = String(
      Math.min(
        MAX_CREW_SIZE,
        Math.max(smallest, (Number(input.value) || crew.size) + by),
      ),
    );
  };
  const others = crew.members.filter((m) => !m.you);
  const hidden = (intent: string) => (
    <>
      <input type="hidden" name="intent" value={intent} />
      <input type="hidden" name="idempotencyKey" value={key} />
    </>
  );
  return (
    <main id="main-content" tabIndex={-1}>
      <PageHead
        title="Edit crew"
        back={{ to: `/crews/${crew.crewId}`, label: crew.name }}
      />
      <div className="wrap form-page">
        <FormResult result={answer} />
        <section className="set-group" aria-labelledby="cs-crew">
          <h2 id="cs-crew" className="t-title">
            Crew
          </h2>
          <Form method="post" className="set-row stack">
            {hidden("rename")}
            <label htmlFor="crew-name" className="t-heading">
              Name
            </label>
            <div className="set-ctl">
              <input
                id="crew-name"
                className="input"
                name="name"
                maxLength={80}
                autoComplete="off"
                required
                defaultValue={crew.name}
                key={crew.name}
              />
              <button
                type="submit"
                className="btn btn-quiet"
                disabled={busy === "rename"}
              >
                {busy === "rename" ? "Saving…" : "Save"}
              </button>
            </div>
          </Form>
          <Form method="post" className="set-row stack">
            {hidden("resize")}
            <div>
              <label htmlFor="crew-size" className="t-heading">
                Places
              </label>
              <span id="crew-size-help" className="t-small">
                {crew.used} in use, so {smallest} to {MAX_CREW_SIZE}
              </span>
            </div>
            <div className="set-ctl cf-step">
              <button
                type="button"
                className="icon-btn"
                aria-label="1 fewer place"
                data-tip="1 fewer"
                onClick={() => step(-1)}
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
                min={smallest}
                max={MAX_CREW_SIZE}
                required
                defaultValue={crew.size}
                key={crew.size}
                aria-describedby="crew-size-help"
              />
              <button
                type="button"
                className="icon-btn"
                aria-label="1 more place"
                data-tip="1 more"
                onClick={() => step(1)}
              >
                <Icon name="plus" />
              </button>
              <button
                type="submit"
                className="btn btn-quiet"
                disabled={busy === "resize"}
              >
                {busy === "resize" ? "Saving…" : "Save"}
              </button>
            </div>
          </Form>
        </section>
        <section className="set-group" aria-labelledby="cs-links">
          <h2 id="cs-links" className="t-title">
            Live invite links
          </h2>
          {crew.invites.length === 0 ? (
            <p className="t-small">No live links. Make one from the crew page.</p>
          ) : null}
          {crew.invites.map((inv) => (
            <Form method="post" className="set-row" key={inv.inviteId}>
              {hidden("revoke")}
              <input type="hidden" name="invite" value={inv.inviteId} />
              <div>
                <span className="t-heading">
                  {inv.mine ? "Your link" : `Made by ${inv.madeBy}`}
                </span>
                <span className="t-small">Works until {dayDate(inv.expiresAt)}</span>
              </div>
              <div className="set-ctl">
                <button
                  type="submit"
                  className="btn btn-quiet"
                  disabled={busy === "revoke" && busyInvite === inv.inviteId}
                >
                  {busy === "revoke" && busyInvite === inv.inviteId
                    ? "Turning off…"
                    : "Turn off"}
                </button>
              </div>
            </Form>
          ))}
        </section>
        {crew.myRole === "owner" ? (
          <section className="set-group" aria-labelledby="cs-owner">
            <h2 id="cs-owner" className="t-title">
              Ownership
            </h2>
            {others.length > 0 ? (
              <Form method="post" className="set-row stack">
                {hidden("transfer")}
                <div>
                  <label htmlFor="crew-owner" className="t-heading">
                    Hand over
                  </label>
                  <span className="t-small">
                    The new owner takes charge. You become an admin.
                  </span>
                </div>
                <div className="set-ctl">
                  <select
                    id="crew-owner"
                    className="select"
                    name="username"
                    required
                    defaultValue=""
                  >
                    <option value="" disabled>
                      Pick a Clasher
                    </option>
                    {others.map((m) => (
                      <option key={m.username} value={m.username}>
                        {m.displayName} (@{m.username})
                      </option>
                    ))}
                  </select>
                  <button
                    type="submit"
                    className="btn btn-danger"
                    disabled={busy === "transfer"}
                  >
                    {busy === "transfer" ? "Handing over…" : "Hand over"}
                  </button>
                </div>
              </Form>
            ) : null}
            <Form method="post" className="set-row stack">
              {hidden("delete")}
              <label className="check">
                <input type="checkbox" name="confirm" required />
                <span>
                  Delete {crew.name} for all {crew.members.length}{" "}
                  {crew.members.length === 1 ? "Clasher" : "Clashers"}
                </span>
              </label>
              <div className="set-ctl">
                <button
                  type="submit"
                  className="btn btn-danger"
                  disabled={busy === "delete"}
                >
                  {busy === "delete" ? "Deleting…" : "Delete crew"}
                </button>
              </div>
            </Form>
          </section>
        ) : null}
      </div>
    </main>
  );
}
