import { data, redirect } from "react-router";
import type { ListedGroup } from "../../lib/account-contracts";
import {
  isInappropriateName,
  normalizeGroupName,
  normalizeSubmittedPlayerTag,
} from "../../lib/account-validation";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import { addedNotice, groupLimit } from "../../lib/group-text";
import type { Route } from "../+types/watchlist-add";

const NO_STORE = { "Cache-Control": "no-store" };

/** One of the account's groups as a place the player can go. */
interface GroupChoice {
  groupId: string;
  name: string;
  count: number;
  /** The player is already in this group. */
  member: boolean;
}

export interface AddToGroupLoaderData {
  /** The player to add, or null when the address holds no readable tag. */
  limits: import("../../lib/account-contracts").GroupLimits | null;
  tag: string | null;
  groups: GroupChoice[];
  addIdempotencyKey: string;
  createIdempotencyKey: string;
  error: WebsiteErrorResponse | null;
}

export interface AddToGroupActionData {
  notice: string | null;
  /** The group the player just joined, for its link. */
  addedTo: string | null;
  fieldErrors: { name?: string; tag?: string };
  generalError: WebsiteErrorResponse | null;
  addIdempotencyKey: string;
  createIdempotencyKey: string;
  values: { name: string; groupId: string };
}

function choices(groups: ListedGroup[], tag: string): GroupChoice[] {
  return groups.map((group) => ({
    groupId: group.groupId,
    name: group.name,
    count: group.tags.length,
    member: group.tags.includes(tag),
  }));
}

/** Account setup, returning to this page once the account exists. */
async function setupRedirect(request: Request): Promise<Response> {
  const { accountSetupPath } = await import("../../server/return-path.server");
  const url = new URL(request.url);
  return redirect(accountSetupPath(url.pathname, url));
}

/**
 * GET /account/watchlists/add/:tag — where a player is saved: into the only
 * group, a chosen one of several, or a first group created on the spot. The
 * tag is in the path so login and account setup return here with it.
 */
export async function loader({ request, params }: Route.LoaderArgs) {
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const { freshIdempotencyKey } = await import("../../server/actions.server");
  const tag = normalizeSubmittedPlayerTag(params.tag);
  const loaded: AddToGroupLoaderData = {
    tag,
    limits: null,
    groups: [],
    addIdempotencyKey: freshIdempotencyKey(),
    createIdempotencyKey: freshIdempotencyKey(),
    error: null,
  };
  if (tag === null) return data(loaded, { status: 400, headers: NO_STORE });
  try {
    const { createPythonClient } = await import("../../services/python.server");
    const { groups, limits } = await createPythonClient(identity).listGroups();
    return data(
      { ...loaded, groups: choices(groups, tag), limits },
      { headers: NO_STORE },
    );
  } catch (cause) {
    const actions = await import("../../server/actions.server");
    if (actions.isAccountNotFoundError(cause)) throw await setupRedirect(request);
    const { safeWebsiteError } = await import("../../server/errors.server");
    return data({ ...loaded, error: safeWebsiteError(cause) }, { headers: NO_STORE });
  }
}

/**
 * POST /account/watchlists/add/:tag — add the player to a chosen group, or, for an
 * account with no groups, create the first one and add the player to it.
 * Same-origin only, with a canonical idempotency UUID for each change.
 */
export async function action({ request, context }: Route.ActionArgs) {
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const actions = await import("../../server/actions.server");
  const players = await import("../../services/group-players.server");
  const adding = await import("../../services/group-add.server");
  const { getWebsiteConfig } = await import("../../server/config.server");
  const form = actions.isSameOrigin(request, getWebsiteConfig().publicOrigin)
    ? await actions.parseBoundedFormData(request)
    : null;
  const values = { name: form?.["name"] ?? "", groupId: form?.["groupId"] ?? "" };
  const reply = (status: number, outcome: Partial<AddToGroupActionData>) =>
    data<AddToGroupActionData>(
      {
        notice: null,
        addedTo: null,
        fieldErrors: {},
        generalError: null,
        addIdempotencyKey: actions.freshIdempotencyKey(),
        createIdempotencyKey: actions.freshIdempotencyKey(),
        values,
        ...outcome,
      },
      { status, headers: NO_STORE },
    );
  const tag = normalizeSubmittedPlayerTag(form?.["tag"] ?? "");
  const addKey = form?.["addIdempotencyKey"] ?? "";
  const createKey = form?.["createIdempotencyKey"] ?? "";
  const creating = form?.["action"] === "create";
  if (
    form === null ||
    tag === null ||
    !actions.isIdempotencyKey(addKey) ||
    (creating && !actions.isIdempotencyKey(createKey))
  ) {
    return reply(400, {
      generalError: {
        error: {
          code: "invalid_input",
          message: "This page is out of date. Reload and try again.",
        },
      },
    });
  }

  const { clientAddressContext } = await import("../../server/client-address.server");
  const clientAddress = context?.get(clientAddressContext);
  const { createPythonClient } = await import("../../services/python.server");
  const client = createPythonClient(identity);
  try {
    const { groups, limits } = await client.listGroups();
    let group: ListedGroup | undefined;
    if (creating) {
      // The form only offers a new group to an account that has none.
      if (groups.length > 0) {
        return reply(409, {
          fieldErrors: { tag: "Choose one of your watchlists below." },
        });
      }
      const name = normalizeGroupName(values.name);
      if (name === null || isInappropriateName(values.name)) {
        return reply(400, {
          fieldErrors: { name: "Choose a watchlist name of 1–80 characters." },
        });
      }
      // Check the player first, so a mistyped tag leaves no empty group behind.
      const refusal = adding.lookupRefusal(
        await players.checkPlayerTag(clientAddress, tag),
        tag,
      );
      if (refusal !== null)
        return reply(refusal.status, { fieldErrors: { tag: refusal.tagError } });
      const created = await client.createGroup({ name }, createKey);
      group = { ...created, players: [] };
    } else {
      group = groups.find((row) => row.groupId === values.groupId);
      if (group === undefined) {
        return reply(values.groupId === "" ? 400 : 404, {
          fieldErrors: {
            tag:
              values.groupId === ""
                ? "Choose a watchlist."
                : "That watchlist no longer exists.",
          },
        });
      }
    }
    const added = await adding.addToGroup(
      identity,
      clientAddress,
      group,
      tag,
      addKey,
      limits.max_players,
    );
    if (!("player" in added)) {
      const tagError = creating
        ? `Created ${group.name}, but: ${added.tagError}`
        : added.tagError;
      return reply(added.status, { fieldErrors: { tag: tagError } });
    }
    return reply(200, {
      notice: addedNotice(added.player, group.name),
      addedTo: group.groupId,
    });
  } catch (cause) {
    if (cause instanceof Response) throw cause;
    if (actions.isAccountNotFoundError(cause)) throw await setupRedirect(request);
    const { status, payload } = cause as {
      status?: number;
      payload?: { error?: unknown };
    };
    const code = payload?.error;
    let limits;
    if (code === "group_full" || code === "group_limit_reached") {
      try {
        limits = (await client.listGroups()).limits;
      } catch (failure) {
        const { safeWebsiteError } = await import("../../server/errors.server");
        return reply(503, { generalError: safeWebsiteError(failure) });
      }
    }
    const tagError = adding.groupTagError(code, tag, limits?.max_players);
    if (tagError !== null)
      return reply(status ?? 422, { fieldErrors: { tag: tagError } });
    if (code === "group_name_conflict") {
      return reply(409, {
        fieldErrors: { name: "A watchlist with this name already exists." },
      });
    }
    if (code === "group_limit_reached")
      return reply(422, { fieldErrors: { name: groupLimit(limits!.max_groups) } });
    const { safeWebsiteError } = await import("../../server/errors.server");
    return reply(503, { generalError: safeWebsiteError(cause) });
  }
}

export function headers() {
  return NO_STORE;
}
