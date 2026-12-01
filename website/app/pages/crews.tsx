import { Link, useLoaderData } from "react-router";
import type { CrewList } from "../lib/crew-contracts";
import type { WebsiteErrorResponse } from "../lib/contracts";
import { Sky } from "../ui/sky";
import { Notice } from "../ui/parts";
import { roleWord } from "../ui/crew";
import "./crews.css";

export { loader } from "./data/crews.server";

export function meta() {
  return [{ title: "Crews · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

export default function CrewsPage() {
  const { list, error } = useLoaderData() as {
    list: CrewList | null;
    error: WebsiteErrorResponse | null;
  };
  const crews = list?.crews ?? [];
  const max = list?.maxCrews;
  const canCreate = max !== undefined && crews.length < max;
  return (
    <main id="main-content" tabIndex={-1} className="cr">
      <Sky>
        <div className="wrap cr-head">
          <div>
            <h1 className="t-display">Crews</h1>
            <p className="lede cr-lede">
              Invite-only groups of up to 100 Legend accounts, with shared boards.
            </p>
          </div>
          {crews.length > 0 ? (
            <div className="cr-new">
              {canCreate ? (
                <Link className="btn" to="/crews/new">
                  Create a crew
                </Link>
              ) : null}
              <span className="t-small">
                {crews.length} of {max} crews
              </span>
            </div>
          ) : null}
        </div>
      </Sky>
      <div className="wrap cr-body">
        {error ? (
          <Notice tone="bad">
            {error.error.message} <a href="/crews">Try again</a>
          </Notice>
        ) : crews.length > 0 ? (
          <ul className="cr-list">
            {crews.map((c) => (
              <li key={c.crewId}>
                <Link className="cr-item" to={`/crews/${c.crewId}`}>
                  <span className="cr-item-main">
                    <span className="t-title">{c.name}</span>
                    <span className="t-small">
                      {c.used} of {c.size} places
                      {roleWord(c.role)
                        ? `, you are ${roleWord(c.role)!.toLowerCase()}`
                        : ""}
                    </span>
                    {/* One pixel seat per place, taken ones filled. */}
                    <span className="cr-seats" aria-hidden="true">
                      {Array.from({ length: c.size }, (_, i) => (
                        <i key={i} className={i < c.used ? "on" : undefined} />
                      ))}
                    </span>
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <section className="empty">
            <p className="t-title">No crews yet</p>
            <p className="lede">
              Start a crew to share live and daily Legend boards, or open an invite link
              from a crew member to join theirs.
            </p>
            {canCreate ? (
              <Link className="btn btn-sky" to="/crews/new">
                Create a crew
              </Link>
            ) : null}
          </section>
        )}
      </div>
    </main>
  );
}
