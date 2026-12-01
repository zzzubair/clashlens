import { useEffect, useRef, useState } from "react";
import {
  Form,
  Link,
  useActionData,
  useFetcher,
  useLoaderData,
  useLocation,
  useNavigation,
  useSearchParams,
} from "react-router";
import type {
  GroupsActionData,
  GroupsLoaderData,
  PreviewPlayer,
} from "./data/watchlists.server";
import type { GroupPlayer, ListedGroup } from "../lib/account-contracts";
import { groupLimit, STATE_LABELS } from "../lib/group-text";
import { canonicalPlayerPath, MAX_PLAYER_TAG_INPUT_LENGTH } from "../lib/player-tag";
import { expireSeasonTrophies, useSeasonEnded } from "../lib/season-end";
import { Sky } from "../ui/sky";
import { DayBars } from "../ui/charts";
import { Delta, IconButton, Notice, num } from "../ui/parts";
import "./watchlists.css";

export { loader, action } from "./data/watchlists.server";

export function meta() {
  return [{ title: "Watchlists · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

function useBack() {
  const location = useLocation();
  return { back: { to: `${location.pathname}${location.search}`, label: "Watchlists" } };
}

export default function WatchlistsPage() {
  const data = useLoaderData() as GroupsLoaderData;
  const actionData = useActionData<GroupsActionData>();
  const seasonEnded = useSeasonEnded(data.seasonEnd);
  const groups = seasonEnded
    ? data.groups.map((g) => ({ ...g, players: g.players.map(expireSeasonTrophies) }))
    : data.groups;
  const preview = (id: string) => {
    const players = data.previews?.[id];
    if (players === undefined) return null;
    return seasonEnded ? players.map(expireSeasonTrophies) : players;
  };
  const navigation = useNavigation();
  const creating =
    navigation.state !== "idle" && navigation.formData?.get("action") === "create";
  const createKey =
    actionData?.action === "create"
      ? actionData.createIdempotencyKey
      : data.createIdempotencyKey;
  const createErrors = actionData?.action === "create" ? actionData.fieldErrors : {};
  const atLimit = !data.error && groups.length >= (data.limits?.max_groups ?? Infinity);
  const [newOpen, setNewOpen] = useState(createErrors.name !== undefined);
  const listTitle = useRef<HTMLHeadingElement>(null);
  const shown = useRef(groups.length);
  useEffect(() => {
    if (groups.length < shown.current && document.activeElement === document.body)
      listTitle.current?.focus();
    shown.current = groups.length;
  }, [groups.length]);

  const createForm = (
    <Form key={createKey} method="post" action="." className="wl-create" replace>
      <input type="hidden" name="action" value="create" />
      <input type="hidden" name="idempotencyKey" value={createKey} />
      <NameField
        id="wl-create-name"
        value={actionData?.action === "create" ? actionData.values.name : ""}
        error={createErrors.name}
        help={
          !data.limits
            ? ""
            : atLimit
              ? groupLimit(data.limits.max_groups)
              : `Up to ${data.limits.max_groups} watchlists of ${data.limits.max_players} players.`
        }
      />
      <button type="submit" className="btn btn-sky" disabled={creating || atLimit}>
        {creating ? "Creating…" : "Create watchlist"}
      </button>
    </Form>
  );

  return (
    <main id="main-content" tabIndex={-1} className="wl">
      <Sky>
        <div className="wrap wl-head">
          <div>
            <h1 className="t-display">Watchlists</h1>
            <p className="lede wl-lede">
              Private lists of up to 20 players, side by side.
            </p>
          </div>
          {groups.length > 0 || data.error ? (
            <button
              type="button"
              className="btn"
              aria-expanded={newOpen}
              aria-controls="wl-new"
              onClick={() => setNewOpen(!newOpen)}
            >
              New watchlist
            </button>
          ) : null}
        </div>
      </Sky>
      <div className="wrap wl-body">
        {groups.length > 0 && newOpen ? (
          <section id="wl-new" className="wl-new" aria-label="Create a watchlist">
            {createForm}
          </section>
        ) : null}
        {actionData?.generalError ? (
          <Notice tone="bad">{actionData.generalError.error.message}</Notice>
        ) : null}
        <h2 className="sr" ref={listTitle} tabIndex={-1}>
          Your watchlists
        </h2>
        {data.error ? (
          <Notice tone="bad">
            Watchlists could not be loaded. <a href="/account/watchlists">Try again</a>
          </Notice>
        ) : groups.length > 0 ? (
          <ul className="wl-list">
            {groups.map((g) => (
              <Group
                key={g.groupId}
                group={g}
                maxPlayers={data.limits?.max_players ?? 20}
                preview={preview(g.groupId)}
                days={data.previewDays ?? null}
                data={data}
                actionData={actionData?.groupId === g.groupId ? actionData : undefined}
              />
            ))}
          </ul>
        ) : (
          <section className="empty">
            <p className="t-title">Make your first watchlist</p>
            <p className="lede">
              Name it, then add players by tag. Your own linked players join every list.
            </p>
            {createForm}
          </section>
        )}
      </div>
    </main>
  );
}

type Panel = "add" | "edit";

function Group({
  group,
  maxPlayers,
  preview,
  days,
  data,
  actionData,
}: {
  group: ListedGroup;
  maxPlayers: number;
  preview: PreviewPlayer[] | null;
  days: string | null;
  data: GroupsLoaderData;
  actionData: GroupsActionData | undefined;
}) {
  const id = group.groupId;
  const add = useFetcher<GroupsActionData>();
  const addForm = useRef<HTMLFormElement>(null);
  const tagInput = useRef<HTMLInputElement>(null);
  const addResult =
    add.data ?? (actionData?.action === "add-player" ? actionData : undefined);
  const checking = add.state !== "idle";
  const tagError = addResult?.fieldErrors.tag;
  useEffect(() => {
    if (add.state === "idle" && add.data?.notice) addForm.current?.reset();
  }, [add.state, add.data]);
  const editResult = actionData?.action === "add-player" ? undefined : actionData;
  const count = group.players.length;
  const yours =
    preview?.filter((p) => p.you && !group.players.some(({ tag }) => tag === p.tag))
      .length ?? 0;
  const [params] = useSearchParams();
  const [panel, setPanel] = useState<Panel | null>(() =>
    actionData === undefined
      ? params.get("group") === id
        ? ((["add", "edit"] as const).find((n) => n === params.get("panel")) ?? null)
        : null
      : editResult === undefined
        ? "add"
        : "edit",
  );
  const toggle = (name: Panel) => {
    setPanel(panel === name ? null : name);
    if (name === "add" && panel !== name)
      requestAnimationFrame(() => tagInput.current?.focus());
  };

  return (
    <li id={`group-${id}`} className="wl-group">
      <div className="wl-group-head">
        <Link to={`/account/watchlists/${id}`} className="wl-name">
          <h3 className="t-title">{group.name}</h3>
          <span className="t-small">
            {count} watched{yours > 0 ? ` + ${yours} yours` : ""}
          </span>
        </Link>
        <div className="wl-tools">
          <IconButton
            icon="plus"
            label={`Add a player to ${group.name}`}
            aria-expanded={panel === "add"}
            aria-controls={`group-${id}-add`}
            onClick={() => toggle("add")}
          />
          <IconButton
            icon="edit"
            label={`Edit ${group.name}`}
            tipSide="left"
            aria-expanded={panel === "edit"}
            aria-controls={`group-${id}-edit`}
            onClick={() => toggle("edit")}
          />
          <Link className="btn btn-sm wl-compare" to={`/account/watchlists/${id}`}>
            Compare
          </Link>
        </div>
      </div>

      <div id={`group-${id}-add`} hidden={panel !== "add"}>
        <add.Form method="post" action="." className="wl-add" ref={addForm}>
          <input type="hidden" name="action" value="add-player" />
          <input type="hidden" name="groupId" value={id} />
          <input
            type="hidden"
            name="idempotencyKey"
            value={addResult?.playerIdempotencyKey ?? data.addIdempotencyKeys[id]}
          />
          <label htmlFor={`wl-add-${id}`} className="t-label">
            Player tag
          </label>
          <div className="wl-add-row">
            <input
              ref={tagInput}
              id={`wl-add-${id}`}
              className="input"
              name="tag"
              placeholder="#2PY0LQ"
              required
              maxLength={MAX_PLAYER_TAG_INPUT_LENGTH}
              autoComplete="off"
              autoCapitalize="characters"
              spellCheck={false}
              defaultValue={tagError ? addResult?.values.tag : ""}
              aria-invalid={tagError ? true : undefined}
              aria-describedby={`wl-add-${id}-msg`}
            />
            <button type="submit" className="btn" disabled={checking}>
              {checking ? "Checking…" : "Add"}
            </button>
          </div>
          <p
            id={`wl-add-${id}-msg`}
            className={tagError ? "error-text" : "t-small"}
            role={tagError ? "alert" : "status"}
          >
            {checking
              ? "Checking the tag with Clash of Clans…"
              : (tagError ??
                addResult?.notice ??
                `${count} of ${maxPlayers} players. Each tag is checked with Clash of Clans first.`)}
          </p>
          {addResult?.generalError ? (
            <Notice tone="bad">{addResult.generalError.error.message}</Notice>
          ) : null}
        </add.Form>
      </div>
      <div id={`group-${id}-edit`} hidden={panel !== "edit"}>
        <Edit group={group} data={data} actionData={editResult} />
      </div>

      {panel === "edit" ? null : count > 0 ? (
        <Members group={group} preview={preview} days={days} />
      ) : (
        <p className="t-small wl-none">
          No players yet.{" "}
          <button type="button" className="link-btn" onClick={() => toggle("add")}>
            Add one
          </button>
        </p>
      )}
    </li>
  );
}

function Members({
  group,
  preview,
  days,
}: {
  group: ListedGroup;
  preview: PreviewPlayer[] | null;
  days: string | null;
}) {
  const back = useBack();
  const rows: (GroupPlayer & Partial<PreviewPlayer>)[] = [
    ...(preview ?? group.players),
  ].sort((a, b) => (b.trophies ?? -1) - (a.trophies ?? -1) || a.tag.localeCompare(b.tag));
  // Each row's rail runs to the list's leader (the gold line), from a floor
  // under the last, so the gaps inside the list are what shows.
  const totals = rows
    .filter((p) => p.state === "tracking" && !p.seasonResetPending)
    .map((p) => p.trophies)
    .filter((t): t is number => t != null);
  const top = totals.length ? Math.max(...totals) : null;
  const low = totals.length ? Math.min(...totals) : 0;
  const floor = top === null ? 0 : low - Math.max(6, (top - low) * 0.25);
  const at = (t: number) => ((t - floor) / Math.max(1, (top ?? 0) - floor)) * 100;
  return (
    <div className="wl-members">
      {preview ? (
        <p className="wl-key t-small" aria-hidden="true">
          <span>Today</span>
          <span title={days ?? undefined}>7 days</span>
          <span>Trophies</span>
        </p>
      ) : null}
      <ol aria-label={`Players in ${group.name}`}>
        {rows.map((p) => (
          <li key={p.tag} className={p.you ? "is-you" : undefined}>
            <Link
              to={canonicalPlayerPath(p.tag)}
              state={back}
              className="wl-who ellipsis"
            >
              {p.name ?? p.tag}
              <span className="sr">
                {" "}
                {p.tag}
                {p.you
                  ? group.players.some(({ tag }) => tag === p.tag)
                    ? ", you"
                    : ", you, not in this watchlist"
                  : ""}
              </span>
            </Link>
            {p.state !== "tracking" ? (
              <span className="t-small wl-state">{STATE_LABELS[p.state]}</span>
            ) : p.seasonResetPending ? (
              <span className="t-small wl-state">Season reset pending</span>
            ) : (
              <>
                {p.days === undefined ? (
                  <span />
                ) : (
                  <>
                    <span className="wl-today">
                      {p.today == null ? (
                        <span className="muted">–</span>
                      ) : (
                        <Delta value={p.today} />
                      )}
                    </span>
                    <DayBars
                      days={p.days.map((v, i) => ({
                        key: String(i),
                        value: v,
                        label: `Day ${i + 1}`,
                      }))}
                      height={24}
                    />
                  </>
                )}
                <span className="t-num wl-tr">
                  {p.trophies === null ? "–" : num(p.trophies)}
                </span>
                {top !== null && totals.length > 1 && p.trophies != null ? (
                  <span className="mini-rail wl-rail" aria-hidden="true">
                    <i style={{ width: `${at(p.trophies)}%` }} />
                  </span>
                ) : null}
              </>
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}

function Edit({
  group,
  data,
  actionData,
}: {
  group: ListedGroup;
  data: GroupsLoaderData;
  actionData: GroupsActionData | undefined;
}) {
  const id = group.groupId;
  const rename = useFetcher<GroupsActionData>();
  const deletion = useFetcher<GroupsActionData>();
  const renameResult =
    rename.data ?? (actionData?.action === "update" ? actionData : undefined);
  const deleteResult =
    deletion.data ?? (actionData?.action === "delete" ? actionData : undefined);
  const removeResult = actionData?.action === "remove-player" ? actionData : undefined;
  const [confirm, setConfirm] = useState(deleteResult !== undefined);
  const saving = rename.state !== "idle";
  const deleting = deletion.state !== "idle";
  return (
    <div className="wl-edit">
      <rename.Form method="post" action="." className="wl-rename">
        <input type="hidden" name="action" value="update" />
        <input type="hidden" name="groupId" value={id} />
        <input
          type="hidden"
          name="idempotencyKey"
          value={renameResult?.updateIdempotencyKey ?? data.updateIdempotencyKeys[id]}
        />
        <NameField
          id={`wl-name-${id}`}
          value={renameResult?.fieldErrors.name ? renameResult.values.name : group.name}
          error={renameResult?.fieldErrors.name}
        />
        <button type="submit" className="btn" disabled={saving}>
          {saving ? "Saving…" : "Save name"}
        </button>
        {!saving && renameResult?.notice ? (
          <p className="t-small" role="status">
            {renameResult.notice}
          </p>
        ) : null}
        {renameResult?.generalError ? (
          <Notice tone="bad">{renameResult.generalError.error.message}</Notice>
        ) : null}
      </rename.Form>

      <section aria-labelledby={`wl-players-${id}`} className="wl-edit-players">
        <h4 id={`wl-players-${id}`} className="t-label">
          Players
        </h4>
        {group.players.length ? (
          <ul>
            {group.players.map((p) => (
              <Remove
                key={p.tag}
                groupId={id}
                groupName={group.name}
                player={p}
                removeKey={data.removeIdempotencyKeys[id]?.[p.tag] ?? ""}
              />
            ))}
          </ul>
        ) : (
          <p className="t-small">No players yet.</p>
        )}
        {removeResult?.notice ? (
          <p className="t-small" role="status">
            {removeResult.notice}
          </p>
        ) : null}
        {removeResult?.fieldErrors.tag ? (
          <p className="error-text" role="alert">
            {removeResult.fieldErrors.tag}
          </p>
        ) : null}
        {removeResult?.generalError ? (
          <Notice tone="bad">{removeResult.generalError.error.message}</Notice>
        ) : null}
      </section>

      <deletion.Form method="post" action="." className="wl-delete">
        <input type="hidden" name="action" value="delete" />
        <input type="hidden" name="groupId" value={id} />
        <input
          type="hidden"
          name="idempotencyKey"
          value={deleteResult?.deleteIdempotencyKey ?? data.deleteIdempotencyKeys[id]}
        />
        <input type="hidden" name="confirm" value="on" />
        {confirm ? (
          <div className="wl-confirm">
            <p>
              Delete {group.name}? This cannot be undone. The players stay on Clash Lens.
            </p>
            <p className="gate-actions">
              <button type="submit" className="btn btn-danger" disabled={deleting}>
                {deleting ? "Deleting…" : "Yes, delete it"}
              </button>
              <button
                type="button"
                className="btn btn-quiet"
                onClick={() => setConfirm(false)}
              >
                Keep it
              </button>
            </p>
          </div>
        ) : (
          <button
            type="button"
            className="btn btn-quiet wl-del"
            onClick={() => setConfirm(true)}
          >
            Delete watchlist
          </button>
        )}
        {deleteResult?.generalError ? (
          <Notice tone="bad">{deleteResult.generalError.error.message}</Notice>
        ) : null}
      </deletion.Form>
    </div>
  );
}

function Remove({
  groupId,
  groupName,
  player,
  removeKey,
}: {
  groupId: string;
  groupName: string;
  player: GroupPlayer;
  removeKey: string;
}) {
  const remove = useFetcher<GroupsActionData>();
  const removing = remove.state !== "idle";
  return (
    <li className="wl-remove">
      <span className="ellipsis">
        <b>{player.name ?? player.tag}</b> <span className="t-small">{player.tag}</span>
      </span>
      <remove.Form method="post" action=".">
        <input type="hidden" name="action" value="remove-player" />
        <input type="hidden" name="groupId" value={groupId} />
        <input type="hidden" name="tag" value={player.tag} />
        <input
          type="hidden"
          name="idempotencyKey"
          value={remove.data?.playerIdempotencyKey ?? removeKey}
        />
        <IconButton
          icon="minus"
          type="submit"
          label={`Remove ${player.name ?? player.tag} from ${groupName}`}
          tipSide="left"
          disabled={removing}
        />
      </remove.Form>
      {remove.data?.fieldErrors.tag ? (
        <p className="error-text" role="alert">
          {remove.data.fieldErrors.tag}
        </p>
      ) : null}
      {remove.data?.generalError ? (
        <Notice tone="bad">{remove.data.generalError.error.message}</Notice>
      ) : null}
    </li>
  );
}

function NameField({
  id,
  value,
  error,
  help,
}: {
  id: string;
  value: string;
  error: string | undefined;
  help?: string;
}) {
  return (
    <label className="field" htmlFor={id}>
      <span className="t-label">Watchlist name</span>
      <input
        id={id}
        className="input"
        name="name"
        autoComplete="off"
        defaultValue={value}
        aria-invalid={error ? true : undefined}
        aria-describedby={error || help ? `${id}-msg` : undefined}
      />
      {error ? (
        <span id={`${id}-msg`} className="error-text" role="alert">
          {error}
        </span>
      ) : help ? (
        <span id={`${id}-msg`} className="t-small">
          {help}
        </span>
      ) : null}
    </label>
  );
}
