import { useEffect, useState } from "react";
import { Form, Link, useActionData, useLoaderData } from "react-router";
import type {
  VerifyPlayerActionData,
  VerifyPlayerLoaderData,
} from "../routes/account.verify-player";
import type { VerificationStatus } from "../lib/account-contracts";
import { usePendingForm } from "../lib/pending-form";
import { PageHead } from "../ui/page-head";
import { Notice } from "../ui/parts";

export { loader, action } from "./data/verify-player.server";

export function meta() {
  return [{ title: "Link your Clash player · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

const SAID: Record<VerificationStatus, string> = {
  linked: "The player was verified and linked to your account.",
  already_linked: "This player is already linked to your account.",
  invalid_token:
    "The API token is invalid or expired. Check the token in Clash of Clans for this player and try again.",
  verification_unavailable:
    "Player verification is temporarily unavailable. Try again later.",
  support_required:
    "This player is linked to another account. The request was recorded for review and the link will not change automatically.",
  in_progress: "Verification is already in progress. Check again shortly.",
};

export default function VerifyPlayerPage() {
  const page = useLoaderData() as VerifyPlayerLoaderData;
  const answer = useActionData<VerifyPlayerActionData>();
  const [token, setToken] = useState("");
  const sending = usePendingForm() !== undefined;
  // The token leaves the page after every try, so it is never left sitting in a field.
  useEffect(() => setToken(""), [answer]);
  const status = answer?.status ?? null;
  const errors = answer?.fieldErrors ?? {};
  return (
    <main id="main-content" tabIndex={-1}>
      <PageHead
        title="Link your Clash player"
        lede="Prove a Clash of Clans player is yours and it joins your profile."
      >
        {page.returnPath ? (
          <p className="t-small">
            {page.crewName
              ? `Then you come back to join ${page.crewName}.`
              : page.toDashboard
                ? "Then you see your dashboard."
                : "Then you go back to where you were."}{" "}
            <Link to={page.returnPath}>Not now</Link>
          </p>
        ) : null}
      </PageHead>
      <div className="wrap form-page">
        {answer?.generalError ? (
          <Notice tone="bad">{answer.generalError.error.message}</Notice>
        ) : null}
        {status ? (
          <div role="status">
            <Notice
              tone={status === "linked" || status === "already_linked" ? "good" : "bad"}
            >
              {SAID[status]}
              {answer?.verificationRequestId ? (
                <span className="t-small"> Reference {answer.verificationRequestId}</span>
              ) : null}
            </Notice>
          </div>
        ) : null}
        <Form method="post" className="vp" noValidate aria-label="Link your Clash player">
          <input
            type="hidden"
            name="idempotencyKey"
            value={answer?.idempotencyKey ?? page.idempotencyKey}
          />
          {page.returnPath ? (
            <input type="hidden" name="return" value={page.returnPath} />
          ) : null}
          <div className="field">
            <label htmlFor="verify-tag" className="t-heading">
              Player tag
            </label>
            <span id="verify-tag-help" className="t-small">
              In the game, open My Profile. The tag sits under your name.
            </span>
            <input
              id="verify-tag"
              className="input t-num"
              name="tag"
              placeholder="#2PY0LQ"
              autoComplete="off"
              autoCapitalize="characters"
              spellCheck={false}
              defaultValue={answer?.values.tag ?? ""}
              aria-invalid={errors.tag ? true : undefined}
              aria-describedby={errors.tag ? "verify-tag-error" : "verify-tag-help"}
            />
            {errors.tag ? (
              <span id="verify-tag-error" className="error-text" role="alert">
                {errors.tag}
              </span>
            ) : null}
          </div>
          <div className="field">
            <label htmlFor="verify-token" className="t-heading">
              API token
            </label>
            <span id="verify-token-help" className="t-small">
              In the game: <b>Settings, More Settings, API token, Show</b>. Copy it here.
              Linking another account? Switch to it in the game first.
            </span>
            <input
              id="verify-token"
              className="input"
              name="token"
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              value={token}
              onChange={(e) => setToken(e.currentTarget.value)}
              aria-invalid={errors.token ? true : undefined}
              aria-describedby={
                errors.token
                  ? "verify-token-help verify-token-privacy verify-token-error"
                  : "verify-token-help verify-token-privacy"
              }
            />
            {errors.token ? (
              <span id="verify-token-error" className="error-text" role="alert">
                {errors.token}
              </span>
            ) : null}
            <span id="verify-token-privacy" className="t-small">
              Used once to confirm the player is yours, never stored.
            </span>
          </div>
          <div>
            <button type="submit" className="btn btn-sky" disabled={sending}>
              {sending ? "Linking…" : "Link player"}
            </button>
          </div>
        </Form>
      </div>
    </main>
  );
}
