import { data, redirect, replace } from "react-router";
import { dayRange } from "../../lib/date-format";
import type { GroupPlayer, ListedGroup } from "../../lib/account-contracts";
import { addedNotice, groupLimit } from "../../lib/group-text";
import {
  isInappropriateName,
  normalizeGroupName,
  normalizeSubmittedPlayerTag,
} from "../../lib/account-validation";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import type { GroupComparison } from "../../lib/group-comparison";
import { isCanonicalUuid } from "../../lib/validation";
import type { Route } from "../+types/watchlists";

const NO_STORE = { "Cache-Control": "no-store" };

const ACTIONS = ["create", "update", "delete", "add-player", "remove-player"] as const;

type GroupAction = (typeof ACTIONS)[number];

/** One row of a card's preview: a player with their result today and on each
 *  of the last 7 finished Legend days, and whether they are the Clasher's own. */
export interface PreviewPlayer extends GroupPlayer {
  you: boolean;
  today: number | null;
  /** The 7 days' total, for screen readers; the bars show it to the eye. */
  net: number | null;
  days: (number | null)[];
}

export interface GroupsLoaderData {
  limits: import("../../lib/account-contracts").GroupLimits | null;
  groups: ListedGroup[];
  /** Each list's players as its comparison reads them, with the Clasher's own
   *  players beside them, by group; a list whose comparison could not be read
   *  has none and shows names and trophies only. */
  previews?: Record<string, PreviewPlayer[]>;
  /** The 7 finished days every preview covers, named once over its bars. */
  previewDays?: string | null;
  /** The Season the members' trophies were read in, once loaded. */
  season: string | null;
  seasonEnd: string | null;
  /** Fresh idempotency key for the create form. */
  createIdempotencyKey: string;
  /** Fresh per-group idempotency keys for the rename forms. */
  updateIdempotencyKeys: Record<string, string>;
  /** Fresh per-group idempotency keys for the delete forms. */
  deleteIdempotencyKeys: Record<string, string>;
  /** Fresh per-group idempotency keys for the add-player forms. */
  addIdempotencyKeys: Record<string, string>;
  /** Fresh idempotency keys for each member's remove button, by group then tag. */
  removeIdempotencyKeys: Record<string, Record<string, string>>;
  error: WebsiteErrorResponse | null;
}

export interface GroupsActionData {
  action: GroupAction;
  /** The group the fresh group keys belong to (all but create). */
  groupId: string | null;
  /** Fresh idempotency key for the next create attempt. */
  createIdempotencyKey: string;
  /** Fresh idempotency key for the next rename attempt on `groupId`. */
  updateIdempotencyKey: string;
  /** Fresh idempotency key for the next delete attempt on `groupId`. */
  deleteIdempotencyKey: string;
  /** Fresh idempotency key for the next add or remove on `groupId`. */
  playerIdempotencyKey: string;
  fieldErrors: { name?: string; tag?: string; confirm?: string };
  /** What happened to the player just added or removed. */
  notice: string | null;
  generalError: WebsiteErrorResponse | null;
  values: { name: string; tag: string; action: string; groupId: string };
}

/**
 * GET /account/watchlists — list only the signed-in account's private groups with
 * explicit create, rename, add-player, remove-player and confirmed-delete
 * forms, each bound to its own idempotency key.
 */
export async function loader({ request }: Route.LoaderArgs): Promise<GroupsLoaderData> {
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  const empty = {
    limits: null,
    groups: [],
    previews: {},
    season: null,
    seasonEnd: null,
    createIdempotencyKey: freshIdempotencyKey(),
    updateIdempotencyKeys: {},
    deleteIdempotencyKeys: {},
    addIdempotencyKeys: {},
    removeIdempotencyKeys: {},
    error: null,
  };
  try {
    const { createPythonClient } = await import("../../services/python.server");
    const { groups, season, calendar, limits } =
      await createPythonClient(identity).listGroups();
    const { getGroupComparison } = await import("../../services/group-comparison.server");
    // Each card shows today and the last 7 days without opening it: every
    // list's comparison is read at once, and one that fails only loses its bars.
    const comparisons = await Promise.all(
      groups.map((group) =>
        group.players.length === 0
          ? null
          : getGroupComparison(identity, group.groupId, 7).catch(() => null),
      ),
    );
    const loaded: GroupsLoaderData = {
      ...empty,
      groups,
      previews: Object.fromEntries(
        groups.flatMap((group, index) => {
          const comparison = comparisons[index];
          return comparison == null ? [] : [[group.groupId, previewPlayers(comparison)]];
        }),
      ),
      // Every list covers the same 7 days, up to the last Reset.
      previewDays: dayRange(
        comparisons.find((comparison) => comparison != null)?.dayStarts ?? [],
      ),
      season,
      seasonEnd: calendar.season_end,
      limits,
    };
    for (const group of groups) {
      loaded.updateIdempotencyKeys[group.groupId] = freshIdempotencyKey();
      loaded.deleteIdempotencyKeys[group.groupId] = freshIdempotencyKey();
      loaded.addIdempotencyKeys[group.groupId] = freshIdempotencyKey();
      loaded.removeIdempotencyKeys[group.groupId] = Object.fromEntries(
        group.players.map((player) => [player.tag, freshIdempotencyKey()]),
      );
    }
    return loaded;
  } catch (cause) {
    const { isAccountNotFoundError } = await import("../../server/actions.server");
    if (isAccountNotFoundError(cause)) {
      const { accountSetupPath } = await import("../../server/return-path.server");
      const url = new URL(request.url);
      throw redirect(accountSetupPath(url.pathname, url));
    }
    const { safeWebsiteError } = await import("../../server/errors.server");
    return { ...empty, error: safeWebsiteError(cause) };
  }
}

/**
 * POST /account/watchlists — create, rename, or delete a private group, or add or
 * remove one player. The action and group ID are explicit, deletion requires
 * an explicit confirmation, and every mutation is same-origin with a
 * canonical idempotency UUID. A player joins only after the game confirms
 * the tag belongs to a real player.
 */
export async function action({ request, context }: Route.ActionArgs) {
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const actions = await import("../../server/actions.server");
  const players = await import("../../services/group-players.server");
  const adding = await import("../../services/group-add.server");
  const { getWebsiteConfig } = await import("../../server/config.server");

  const config = getWebsiteConfig();
  if (!actions.isSameOrigin(request, config.publicOrigin)) {
    return errorResponse(403, {
      error: { code: "forbidden", message: "This action is not allowed." },
    });
  }
  const form = await actions.parseBoundedFormData(request);
  if (form === null) return invalidFormResponse();
  const idempotencyKey = form["idempotencyKey"] ?? "";
  if (!actions.isIdempotencyKey(idempotencyKey)) return invalidFormResponse();

  const actionMode = (form["action"] ?? "") as GroupAction;
  const groupId = form["groupId"] ?? "";
  if (!ACTIONS.includes(actionMode)) return invalidFormResponse();
  if (actionMode !== "create" && !isCanonicalUuid(groupId)) {
    return invalidFormResponse();
  }
  const values = {
    name: form["name"] ?? "",
    tag: form["tag"] ?? "",
    action: actionMode,
    groupId,
  };
  const reply = (status: number, outcome: Partial<GroupsActionData>) =>
    data<GroupsActionData>(
      {
        action: actionMode,
        groupId,
        createIdempotencyKey: actions.freshIdempotencyKey(),
        updateIdempotencyKey: actions.freshIdempotencyKey(),
        deleteIdempotencyKey: actions.freshIdempotencyKey(),
        playerIdempotencyKey: actions.freshIdempotencyKey(),
        fieldErrors: {},
        notice: null,
        generalError: null,
        values,
        ...outcome,
      },
      { status, headers: NO_STORE },
    );
  if (actionMode === "delete" && form["confirm"] !== "on") {
    return reply(400, { fieldErrors: { confirm: "Confirm the deletion to continue." } });
  }

  const normalizedName = normalizeGroupName(values.name);
  if (actionMode === "create" || actionMode === "update") {
    if (normalizedName === null) {
      return reply(400, {
        fieldErrors: {
          name: "Watchlist name must be 1–80 characters, with no line breaks or hidden characters.",
        },
      });
    }
    if (isInappropriateName(values.name)) {
      return reply(400, { fieldErrors: { name: "Choose a different watchlist name." } });
    }
  }
  const tag = normalizeSubmittedPlayerTag(values.tag);
  if ((actionMode === "add-player" || actionMode === "remove-player") && tag === null) {
    return reply(400, { fieldErrors: { tag: adding.INVALID_TAG } });
  }

  const { createPythonClient } = await import("../../services/python.server");
  const client = createPythonClient(identity);
  try {
    if (actionMode === "create") {
      const created = await client.createGroup(
        { name: normalizedName as string },
        idempotencyKey,
      );
      throw redirect(`/account/watchlists#group-${created.groupId}`);
    } else if (actionMode === "update") {
      await client.updateGroup(
        groupId,
        { name: normalizedName as string },
        idempotencyKey,
      );
      return reply(200, { notice: "Saved the new name." });
    } else if (actionMode === "delete") {
      await client.deleteGroup(groupId, idempotencyKey);
    } else if (actionMode === "remove-player") {
      await players.removeGroupPlayer(identity, groupId, tag as string, idempotencyKey);
      return reply(200, { notice: `Removed ${tag} from the watchlist.` });
    } else {
      // Refuse duplicates and a full group before spending a player lookup.
      const list = await client.listGroups();
      const group = list.groups.find((row) => row.groupId === groupId);
      if (group === undefined) return reply(404, { generalError: GROUP_GONE });
      const { clientAddressContext } = await import("../../server/client-address.server");
      const added = await adding.addToGroup(
        identity,
        context?.get(clientAddressContext),
        group,
        tag as string,
        idempotencyKey,
        list.limits.max_players,
      );
      return "player" in added
        ? reply(200, { notice: addedNotice(added.player) })
        : reply(added.status, { fieldErrors: { tag: added.tagError } });
    }
  } catch (cause) {
    if (cause instanceof Response) throw cause;
    if (actions.isAccountNotFoundError(cause)) throw redirect("/account/setup");
    const pythonError = cause as { status?: number; payload?: unknown };
    const code = isRecord(pythonError.payload) ? pythonError.payload.error : undefined;
    let limits;
    if (code === "group_full" || code === "group_limit_reached") {
      try {
        limits = (await client.listGroups()).limits;
      } catch (failure) {
        const { safeWebsiteError } = await import("../../server/errors.server");
        return reply(503, { generalError: safeWebsiteError(failure) });
      }
    }
    const tagError = adding.groupTagError(code, tag ?? "", limits?.max_players);
    if (tagError !== null) {
      return reply(pythonError.status ?? 422, { fieldErrors: { tag: tagError } });
    }
    if (pythonError.status === 409 && code === "group_name_conflict") {
      return reply(409, {
        fieldErrors: { name: "A watchlist with this name already exists." },
      });
    }
    if (code === "group_limit_reached") {
      return reply(422, {
        fieldErrors: { name: groupLimit(limits!.max_groups) },
      });
    }
    if (
      pythonError.status === 422 &&
      (actionMode === "create" || actionMode === "update")
    ) {
      return reply(422, {
        fieldErrors: {
          name: "This watchlist was not accepted. Choose a different name.",
        },
      });
    }
    const { safeWebsiteError } = await import("../../server/errors.server");
    const safeError = safeWebsiteError(cause);
    return reply(422, {
      generalError:
        pythonError.status === 404 && code === "group_not_found"
          ? GROUP_GONE
          : actionMode === "create" &&
              (safeError.error.code === "unavailable" ||
                safeError.error.code === "malformed")
            ? {
                error: {
                  code: safeError.error.code,
                  message:
                    "Could not confirm the watchlist was created. Refresh the page before trying again.",
                },
              }
            : safeError,
    });
  }
  // Replace the deleted group's history entry so Back does not return to it.
  throw replace("/account/watchlists");
}

function previewPlayers(comparison: GroupComparison): PreviewPlayer[] {
  return comparison.players.map((player) => ({
    tag: player.tag,
    name: player.name,
    trophies: player.trophies,
    seasonResetPending: player.seasonResetPending,
    state: player.status,
    you: player.you,
    today: player.today?.net ?? null,
    net: player.net,
    days: player.days.map((day) => day.net),
  }));
}

const GROUP_GONE: WebsiteErrorResponse = {
  error: {
    code: "conflict",
    message: "The watchlist no longer exists. Refresh the page.",
  },
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

async function errorResponse(status: number, generalError: WebsiteErrorResponse) {
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  return data<GroupsActionData>(
    {
      action: "create",
      groupId: null,
      createIdempotencyKey: freshIdempotencyKey(),
      updateIdempotencyKey: freshIdempotencyKey(),
      deleteIdempotencyKey: freshIdempotencyKey(),
      playerIdempotencyKey: freshIdempotencyKey(),
      fieldErrors: {},
      notice: null,
      generalError,
      values: { name: "", tag: "", action: "create", groupId: "" },
    },
    { status, headers: NO_STORE },
  );
}

async function invalidFormResponse() {
  return errorResponse(400, {
    error: {
      code: "invalid_input",
      message: "Check the submitted value and try again.",
    },
  });
}

export function headers() {
  return NO_STORE;
}
