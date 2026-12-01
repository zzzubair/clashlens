import {
  Form,
  Link,
  useActionData,
  useLoaderData,
  type ShouldRevalidateFunctionArgs,
} from "react-router";
import type {
  AddToGroupActionData,
  AddToGroupLoaderData,
} from "../routes/account.groups.add";
import { addToGroupPath, canonicalPlayerPath } from "../lib/player-tag";
import { usePendingForm } from "../lib/pending-form";
import { PageHead } from "../ui/page-head";
import { Notice } from "../ui/parts";
import "./crews.css";

export { loader, action } from "./data/watchlist-add.server";

export function meta() {
  return [{ title: "Add to a watchlist · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

/** A refused save can follow a change, such as a first watchlist made, so the choices reload. */
export function shouldRevalidate({
  formMethod,
  defaultShouldRevalidate,
}: ShouldRevalidateFunctionArgs) {
  return formMethod === undefined ? defaultShouldRevalidate : true;
}

export default function AddToWatchlistPage() {
  const page = useLoaderData() as AddToGroupLoaderData;
  const answer = useActionData<AddToGroupActionData>();
  const busy = usePendingForm() !== undefined;
  const { tag, groups } = page;
  const max = page.limits?.max_players ?? 20;
  const addKey = answer?.addIdempotencyKey ?? page.addIdempotencyKey;
  const createKey = answer?.createIdempotencyKey ?? page.createIdempotencyKey;
  const errors = answer?.fieldErrors ?? {};
  const open = groups.filter((g) => !g.member && g.count < max);
  const only = groups.length === 1 ? groups[0] : undefined;
  return (
    <main id="main-content" tabIndex={-1}>
      <PageHead
        title={tag === null ? "Add to a watchlist" : `Add ${tag} to a watchlist`}
        lede="Watchlists are private. Only you see them."
        back={tag ? { to: canonicalPlayerPath(tag), label: tag } : undefined}
      >
        {answer?.notice ? (
          <p className="saved-line" role="status">
            {answer.notice}{" "}
            <Link to={`/account/watchlists#group-${answer.addedTo}`}>
              Open watchlists
            </Link>
          </p>
        ) : null}
      </PageHead>
      <div className="wrap form-page">
        {answer?.generalError ? (
          <Notice tone="bad">{answer.generalError.error.message}</Notice>
        ) : null}
        {tag === null ? (
          <Notice tone="bad">
            That player tag could not be read. Open a player and choose Add to watchlist
            again.
          </Notice>
        ) : page.error ? (
          <Notice tone="bad">
            Your watchlists could not be loaded.{" "}
            <a href={addToGroupPath(tag)}>Try again</a>
          </Notice>
        ) : (
          <Form method="post" action="." className="cf">
            <input type="hidden" name="tag" value={tag} />
            <input type="hidden" name="addIdempotencyKey" value={addKey} />
            {groups.length === 0 ? (
              <>
                <input type="hidden" name="action" value="create" />
                <input type="hidden" name="createIdempotencyKey" value={createKey} />
                <div className="field">
                  <label htmlFor="add-group-name" className="t-heading">
                    Name your first watchlist
                  </label>
                  <input
                    id="add-group-name"
                    className="input"
                    name="name"
                    autoComplete="off"
                    required
                    defaultValue={answer?.values.name ?? ""}
                    aria-invalid={errors.name ? true : undefined}
                    aria-describedby="add-group-name-message"
                  />
                  <span
                    id="add-group-name-message"
                    className={errors.name ? "error-text" : "t-small"}
                    role={errors.name ? "alert" : undefined}
                  >
                    {errors.name ?? `${tag} goes straight into it.`}
                  </span>
                </div>
                <div>
                  <button type="submit" className="btn btn-sky" disabled={busy}>
                    {busy ? "Adding…" : "Create and add"}
                  </button>
                </div>
              </>
            ) : only ? (
              <>
                <input type="hidden" name="action" value="add" />
                <input type="hidden" name="groupId" value={only.groupId} />
                <p className="lede">
                  {only.member
                    ? `${tag} is already in ${only.name}, your only watchlist.`
                    : only.count >= max
                      ? `${only.name} already has ${max} players, the most a watchlist holds. Remove one there first.`
                      : `${only.name} is your only watchlist, so ${tag} goes there.`}
                </p>
                <div>
                  <button
                    type="submit"
                    className="btn btn-sky"
                    disabled={busy || open.length === 0}
                  >
                    {busy ? "Adding…" : `Add to ${only.name}`}
                  </button>
                </div>
              </>
            ) : (
              <fieldset className="field">
                <legend className="t-heading">Pick a watchlist</legend>
                <input type="hidden" name="action" value="add" />
                <ul className="cf-pick">
                  {groups.map((g) => {
                    const full = g.count >= max;
                    const off = g.member || full;
                    return (
                      <li key={g.groupId}>
                        <label className="cf-acct" data-off={off ? "" : undefined}>
                          <input
                            type="radio"
                            name="groupId"
                            value={g.groupId}
                            required
                            disabled={off}
                            defaultChecked={answer?.values.groupId === g.groupId}
                          />
                          <span className="cf-who">
                            <b>{g.name}</b>
                            <span className="t-small">
                              {g.member
                                ? `${tag} is already here`
                                : full
                                  ? "Full"
                                  : `${g.count} of ${max} players`}
                            </span>
                          </span>
                        </label>
                      </li>
                    );
                  })}
                </ul>
                <div className="cf-go">
                  <button
                    type="submit"
                    className="btn btn-sky"
                    disabled={busy || open.length === 0}
                  >
                    {busy ? "Adding…" : "Add"}
                  </button>
                </div>
              </fieldset>
            )}
            {errors.tag ? (
              <span className="error-text" role="alert">
                {errors.tag}
              </span>
            ) : null}
          </Form>
        )}
      </div>
    </main>
  );
}
