import { useState, type FormEvent } from "react";
import { Form, useActionData, useLoaderData } from "react-router";
import type { SetupActionData, SetupLoaderData } from "../routes/account.setup";
import {
  isInappropriateName,
  normalizeDisplayName,
  normalizeUsername,
} from "../lib/account-validation";
import { usePendingForm } from "../lib/pending-form";
import { PageHead } from "../ui/page-head";
import { Notice } from "../ui/parts";

export { loader, action } from "./data/setup.server";

export function meta() {
  return [{ title: "Create your account · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

type Errors = { username?: string; displayName?: string };

export default function SetupPage() {
  const page = useLoaderData() as SetupLoaderData;
  const answer = useActionData<SetupActionData>();
  const creating = usePendingForm() !== undefined;
  const switching = usePendingForm("/logout") !== undefined;
  const values = answer?.values ?? { username: "", displayName: "" };
  const [mine, setMine] = useState<Errors>({});
  const userError = answer?.fieldErrors.username ?? mine.username;
  const nameError = answer?.fieldErrors.displayName ?? mine.displayName;
  function check(event: FormEvent<HTMLFormElement>) {
    const form = new FormData(event.currentTarget);
    const username = String(form.get("username") ?? "");
    const displayName = String(form.get("displayName") ?? "");
    const errors: Errors = {};
    if (normalizeUsername(username) === null)
      errors.username =
        "Start with a letter, then 3–32 lowercase letters, numbers or underscores.";
    else if (isInappropriateName(username))
      errors.username = "Choose a different username.";
    if (normalizeDisplayName(displayName) === null)
      errors.displayName = "1–80 characters, no line breaks or hidden characters.";
    else if (isInappropriateName(displayName))
      errors.displayName = "Choose a different display name.";
    setMine(errors);
    if (errors.username || errors.displayName) event.preventDefault();
  }
  return (
    <main id="main-content" tabIndex={-1}>
      <PageHead
        title="Choose your username"
        lede={
          page.crewName
            ? `Then you join ${page.crewName}.`
            : "Then you link your Clash player."
        }
      />
      <div className="wrap form-page">
        {answer?.generalError ? (
          <Notice tone="bad">{answer.generalError.error.message}</Notice>
        ) : null}
        <Form
          method="post"
          className="vp"
          onSubmit={check}
          noValidate
          aria-label="Account setup"
        >
          <input
            type="hidden"
            name="idempotencyKey"
            value={answer?.idempotencyKey ?? page.idempotencyKey}
          />
          <input type="hidden" name="returnPath" value={page.returnPath} />
          <div className="field">
            <label htmlFor="setup-username" className="t-heading">
              Username
            </label>
            <input
              id="setup-username"
              className="input"
              name="username"
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              defaultValue={values.username}
              aria-invalid={userError ? true : undefined}
              aria-describedby={
                userError ? "setup-username-error" : "setup-username-help"
              }
            />
            {userError ? (
              <span id="setup-username-error" className="error-text" role="alert">
                {userError}
              </span>
            ) : (
              <span id="setup-username-help" className="t-small">
                Lowercase letters, numbers and _, starting with a letter. It cannot change
                later.
              </span>
            )}
          </div>
          <div className="field">
            <label htmlFor="setup-display-name" className="t-heading">
              Display name
            </label>
            <input
              id="setup-display-name"
              className="input"
              name="displayName"
              autoComplete="nickname"
              defaultValue={values.displayName}
              aria-invalid={nameError ? true : undefined}
              aria-describedby={
                nameError ? "setup-display-name-error" : "setup-display-name-help"
              }
            />
            {nameError ? (
              <span id="setup-display-name-error" className="error-text" role="alert">
                {nameError}
              </span>
            ) : (
              <span id="setup-display-name-help" className="t-small">
                Shown on your profile, up to 80 characters.
              </span>
            )}
          </div>
          <div>
            <button
              type="submit"
              className="btn btn-sky"
              disabled={creating || switching}
            >
              {creating ? "Creating account…" : "Create account"}
            </button>
          </div>
        </Form>
        <Form method="post" action="/logout">
          <input type="hidden" name="idempotencyKey" value={page.idempotencyKey} />
          <input type="hidden" name="signUp" value={page.returnPath} />
          <button type="submit" className="link-btn tap" disabled={creating || switching}>
            {switching ? "Switching…" : "Not you? Use a different sign-in"}
          </button>
        </Form>
      </div>
    </main>
  );
}
