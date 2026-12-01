import { Form, Link, useActionData, useLoaderData } from "react-router";
import type { UnlinkPlayerLoaderData } from "../routes/account.players.$tag.unlink";
import type { HandOverCrew } from "../services/unlink-player.server";
import { usePendingForm } from "../lib/pending-form";
import { PageHead } from "../ui/page-head";
import { Notice } from "../ui/parts";

export { loader, action } from "./data/unlink.server";

export function meta() {
  return [{ title: "Unlink player · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

const SETTINGS = "/account/settings";

export default function UnlinkPage() {
  const page = useLoaderData() as UnlinkPlayerLoaderData;
  const answer = useActionData() as
    { idempotencyKey: string } | { handOver: HandOverCrew[] } | undefined;
  const unlinking = usePendingForm() !== undefined;
  const failed = answer && "idempotencyKey" in answer ? answer : null;
  const handOver = answer && "handOver" in answer ? answer.handOver : page.handOver;
  const { player, nextDefault } = page;
  const name = player.name ?? player.tag;
  return (
    <main id="main-content" tabIndex={-1}>
      <PageHead
        title={`Unlink ${name}?`}
        back={{ to: SETTINGS, label: "Settings" }}
        lede={player.tag}
      />
      <div className="wrap form-page">
        {failed ? <Notice tone="bad">{name} was not unlinked. Try again.</Notice> : null}
        <section className="ul-cols">
          <div>
            <h2 className="t-title">Stops</h2>
            <ul className="ul-list">
              <li>{name} leaves your Clash Lens account and your profile.</li>
              <li>
                Discord alerts, the daily summary and your stream overlay stop for {name}.
              </li>
              <li>
                {name} leaves its crews. If it was your only player in a crew you do not
                own, you leave that crew too.
              </li>
              {nextDefault ? (
                <li>
                  The Discord bot&apos;s /stats uses {nextDefault.name ?? nextDefault.tag}{" "}
                  instead.
                </li>
              ) : null}
            </ul>
          </div>
          <div>
            <h2 className="t-title">Stays</h2>
            <ul className="ul-list">
              <li>
                {name} itself, with its Legend days, rankings and history. Anyone can
                still look it up.
              </li>
              <li>You can link it again any time with its API token.</li>
            </ul>
          </div>
        </section>
        {handOver.length > 0 ? (
          <section className="set-group">
            <h2 className="t-title">Hand over first</h2>
            <p className="lede">
              {name} is your only player in{" "}
              {new Intl.ListFormat("en-GB").format(handOver.map((c) => c.name))},{" "}
              {handOver.length === 1 ? "a crew" : "crews"} you own. Hand{" "}
              {handOver.length === 1 ? "it" : "each one"} to another member or delete it,
              then come back.
            </p>
            <div className="ul-acts">
              {handOver.map((c) => (
                <Link
                  key={c.crewId}
                  className="btn btn-sky"
                  to={`/crews/${c.crewId}/settings`}
                >
                  Edit {c.name}
                </Link>
              ))}
              <Link className="btn btn-quiet" to={SETTINGS}>
                Cancel
              </Link>
            </div>
          </section>
        ) : (
          <Form method="post" className="ul-acts">
            <input
              type="hidden"
              name="idempotencyKey"
              value={failed?.idempotencyKey ?? page.idempotencyKey}
            />
            <button type="submit" className="btn btn-danger" disabled={unlinking}>
              {unlinking ? `Unlinking ${name}…` : `Unlink ${name}`}
            </button>
            <Link className="btn btn-quiet" to={SETTINGS}>
              Cancel
            </Link>
          </Form>
        )}
      </div>
    </main>
  );
}
