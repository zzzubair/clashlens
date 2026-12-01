import { Form, Link, useActionData, useLoaderData, useNavigation } from "react-router";
import type { SettingsActionData, SettingsLoaderData } from "../routes/account.settings";
import type { VerifiedPlayer } from "../lib/account-contracts";
import { usePendingForm } from "../lib/pending-form";
import { PageHead } from "../ui/page-head";
import { Icon } from "../ui/icons";
import { Notice } from "../ui/parts";

export { loader, action } from "./data/settings.server";

export function meta() {
  return [{ title: "Settings · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

const PROVIDERS = [
  ["google", "Google"],
  ["discord", "Discord"],
] as const;

export default function SettingsPage() {
  const page = useLoaderData() as SettingsLoaderData;
  const answer = useActionData<SettingsActionData>();
  const navigation = useNavigation();
  const sent = usePendingForm();
  const intent = sent?.get("intent") ?? null;
  const savingName = intent === "display-name";
  const nameError = savingName ? null : (answer?.displayNameError ?? null);
  if (page.error)
    return (
      <main id="main-content" tabIndex={-1}>
        <PageHead title="Settings" />
        <div className="wrap form-page">
          <Notice tone="bad">
            Your settings could not be loaded. <a href="/account/settings">Try again</a>
          </Notice>
        </div>
      </main>
    );
  const key = answer?.idempotencyKey ?? page.idempotencyKey;
  return (
    <main id="main-content" tabIndex={-1}>
      <PageHead
        title="Settings"
        back={{
          to: `/users/${encodeURIComponent(page.username)}`,
          label: "Your profile",
        }}
      >
        {page.saved && !answer ? (
          <p className="saved-line" role="status">
            {page.saved.text}
          </p>
        ) : null}
      </PageHead>
      <div className="wrap form-page">
        {answer?.error ? <Notice tone="bad">{answer.error.error.message}</Notice> : null}
        <section className="set-group" aria-labelledby="set-profile">
          <h2 id="set-profile" className="t-title">
            Profile
          </h2>
          <Form method="post" className="set-row stack" noValidate>
            <input type="hidden" name="intent" value="display-name" />
            <input type="hidden" name="idempotencyKey" value={key} />
            <div>
              <label htmlFor="set-name" className="t-heading">
                Display name
              </label>
              {nameError ? (
                <span id="set-name-error" className="error-text" role="alert">
                  {nameError}
                </span>
              ) : (
                <span className="t-small">Shown on your profile and in crews.</span>
              )}
            </div>
            <div className="set-ctl">
              <input
                id="set-name"
                className="input"
                name="displayName"
                autoComplete="nickname"
                defaultValue={answer?.displayName ?? page.displayName}
                aria-invalid={nameError ? true : undefined}
                aria-describedby={nameError ? "set-name-error" : undefined}
              />
              <button type="submit" className="btn" disabled={savingName}>
                {savingName ? "Saving…" : "Save"}
              </button>
            </div>
          </Form>
          <div className="set-row">
            <div>
              <span className="t-heading">Username</span>
              <span className="t-small">Usernames can’t be changed.</span>
            </div>
            <span className="t-heading">@{page.username}</span>
          </div>
        </section>

        <section className="set-group" aria-labelledby="set-players">
          <h2 id="set-players" className="t-title">
            Clash players
          </h2>
          {page.players.length ? (
            <>
              <p id="set-default-help" className="t-small">
                The Discord bot’s /stats uses your default player when you don’t name one.
              </p>
              <ul>
                {page.players.map((p) => (
                  <Player
                    key={p.tag}
                    p={p}
                    isDefault={page.defaultPlayer === p.tag}
                    saving={intent === "default-player" && sent?.get("tag") === p.tag}
                    idempotencyKey={key}
                  />
                ))}
              </ul>
            </>
          ) : (
            <p className="t-small">You haven’t linked a Clash player yet.</p>
          )}
          <p>
            <Link className="btn" to="/account/verify-player">
              {page.players.length ? "Link another player" : "Link your Clash player"}
            </Link>
          </p>
        </section>

        <section className="set-group" aria-labelledby="set-sign-in">
          <h2 id="set-sign-in" className="t-title">
            Sign-in
          </h2>
          <ul>
            {PROVIDERS.map(([provider, label]) => {
              const connected = page.providers.includes(provider);
              const only = connected && page.providers.length === 1;
              const action = connected ? "unlink" : "link";
              const busy =
                navigation.formData?.get("intent") === action &&
                navigation.formData.get("provider") === provider;
              return (
                <li key={provider} className="set-row">
                  <div>
                    <span className="t-heading">{label}</span>
                    <span className="t-small" id={`set-${provider}`}>
                      {only
                        ? "Connected. It is your only way in, so connect another before you disconnect it."
                        : connected
                          ? "Connected."
                          : "Not connected."}
                    </span>
                  </div>
                  <Form method="post">
                    <input type="hidden" name="intent" value={action} />
                    <input type="hidden" name="provider" value={provider} />
                    <input type="hidden" name="idempotencyKey" value={key} />
                    <button
                      type="submit"
                      className={`btn${connected ? " btn-quiet" : ""}`}
                      disabled={only || busy}
                      aria-describedby={`set-${provider}`}
                    >
                      {busy
                        ? connected
                          ? "Disconnecting…"
                          : `Opening ${label}…`
                        : connected
                          ? "Disconnect"
                          : "Connect"}
                    </button>
                  </Form>
                </li>
              );
            })}
          </ul>
        </section>
      </div>
    </main>
  );
}

function Player({
  p,
  isDefault,
  saving,
  idempotencyKey,
}: {
  p: VerifiedPlayer;
  isDefault: boolean;
  saving: boolean;
  idempotencyKey: string;
}) {
  const id = `set-p-${p.tag.slice(1)}`;
  return (
    <li className="set-row">
      <div id={id}>
        <span className="t-heading">{p.name ?? p.tag}</span>
        <span className="t-small">{p.tag}</span>
      </div>
      <div className="set-ctl">
        {isDefault ? (
          <span className="t-label up">Default player</span>
        ) : (
          <Form method="post">
            <input type="hidden" name="intent" value="default-player" />
            <input type="hidden" name="tag" value={p.tag} />
            <input type="hidden" name="idempotencyKey" value={idempotencyKey} />
            <button
              type="submit"
              className="btn btn-sm btn-quiet"
              disabled={saving}
              aria-describedby={`${id} set-default-help`}
            >
              {saving ? "Saving…" : "Make default"}
            </button>
          </Form>
        )}
        <Link
          className="icon-btn"
          to={`/account/players/${encodeURIComponent(p.tag)}/unlink`}
          aria-label={`Unlink ${p.name ?? p.tag}`}
          data-tip="Unlink"
          data-tip-side="left"
        >
          <Icon name="trash" />
        </Link>
      </div>
    </li>
  );
}
