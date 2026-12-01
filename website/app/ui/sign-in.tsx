import { Link, useLoaderData } from "react-router";
import type { SignInPageData } from "../server/sign-in-page.server";
import { needsAccountText } from "./gate";
import { Sky } from "./sky";
import { TrophyStep } from "./pixel";

const NAMES = { google: "Google", discord: "Discord" } as const;

/** Sign in and Create account: one page, two ways in, no email asked. */
export function SignInView({
  data,
  mode,
}: {
  data: SignInPageData;
  mode: "login" | "signup";
}) {
  const back = encodeURIComponent(data.returnPath);
  const signup = mode === "signup";
  const path = data.returnPath.split(/[?#]/)[0];
  const reason =
    /^\/(crews|account\/.)/.test(path) && !path.startsWith("/crews/join/")
      ? needsAccountText(path)
      : null;
  const none = !signup ? data.noAccount : null;
  return (
    <main id="main-content" tabIndex={-1} className="si">
      <Sky className="si-top" hero>
        <div className="wrap si-head">
          <h1 className="t-display">
            {none ? "No account found" : signup ? "Create your account" : "Sign in"}
          </h1>
          <p className="lede si-lede">
            {none
              ? `No Clash Lens account uses this ${NAMES[none]} sign-in.`
              : reason
                ? `${reason.title}: ${reason.reason}`
                : data.crewName
                  ? `To join ${data.crewName}${signup ? "." : ", use the account you signed up with."}`
                  : signup
                    ? "Free. Player pages stay public without one."
                    : "Use the account you signed up with."}
          </p>
          {/* Your own step, waiting on the horizon for its number. */}
          <div className="si-step" aria-hidden="true">
            <TrophyStep place="You" value="?">
              <span>your trophies, live</span>
            </TrophyStep>
          </div>
        </div>
      </Sky>
      <div className="wrap si-body">
        {!data.loginAvailable ? (
          <section className="empty" role="alert">
            <p className="t-title">Sign-in is not available right now</p>
            <p className="lede">Public player data is still open to everyone.</p>
          </section>
        ) : none ? (
          <div className="si-ways">
            <Link
              className="btn btn-sky si-way"
              to={`/auth/${none}?returnPath=${back}&signup=1`}
            >
              Create account with {NAMES[none]}
            </Link>
            <Link
              className="btn si-way"
              to={`/auth/${none === "google" ? "discord" : "google"}?returnPath=${back}`}
            >
              Try {NAMES[none === "google" ? "discord" : "google"]} instead
            </Link>
          </div>
        ) : (
          <>
            <div className="si-ways">
              <Link
                className="btn si-way si-google"
                to={`/auth/google?returnPath=${back}${signup ? "&signup=1" : ""}`}
              >
                {signup ? "Sign up" : "Sign in"} with Google
              </Link>
              <Link
                className="btn si-way si-discord"
                to={`/auth/discord?returnPath=${back}${signup ? "&signup=1" : ""}`}
              >
                {signup ? "Sign up" : "Sign in"} with Discord
              </Link>
            </div>
            <p className="si-switch">
              {signup ? "Have an account? " : "New here? "}
              <Link to={`/${signup ? "login" : "signup"}?returnPath=${back}`}>
                {signup ? "Sign in" : "Create account"}
              </Link>
            </p>
            <p className="t-small">
              Clash Lens never asks for your email. <Link to="/privacy">Privacy</Link>
            </p>
          </>
        )}
      </div>
    </main>
  );
}

/** What a Google or Discord sign-in that went wrong shows. */
export function CallbackError({ provider }: { provider: "Google" | "Discord" }) {
  const data = useLoaderData() as { error: { code: string; message: string } | null };
  return (
    <main id="main-content" tabIndex={-1}>
      <Sky>
        <div className="wrap ph">
          <h1 className="t-display">Sign-in did not finish</h1>
        </div>
      </Sky>
      <div className="wrap gate-body">
        <div className="empty is-error" role="alert">
          <p className="lede">
            {data.error?.message ??
              `${provider} sign-in could not be completed. Try again.`}
          </p>
          <Link className="btn btn-sky" to="/login">
            Sign in again
          </Link>
        </div>
      </div>
    </main>
  );
}
