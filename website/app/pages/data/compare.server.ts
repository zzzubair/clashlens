import { data, redirect } from "react-router";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import { type ComparisonDays, type GroupComparison } from "../../lib/group-comparison";
import { isCanonicalUuid } from "../../lib/validation";
import type { Route } from "../+types/compare";

const NO_STORE = { "Cache-Control": "no-store" };

const SORTS = {
  trophies: "Trophies",
  net: "Trophies a day",
  attack: "Attack",
  defense: "Defense",
} as const;

type SortKey = keyof typeof SORTS;

export interface GroupCompareLoaderData {
  comparison: GroupComparison | null;
  days: ComparisonDays;
  sort: SortKey;
  notFound: boolean;
  tooLarge: string | null;
  error: WebsiteErrorResponse | null;
}

/**
 * GET /account/watchlists/:groupId — one private group side by side over the
 * same ended Legend days, read for the signed-in account only.
 */
export async function loader({ request, params }: Route.LoaderArgs) {
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const url = new URL(request.url);
  const requestedDays = Number(url.searchParams.get("days") ?? "7");
  // Unsupported address values keep the old default without a rejected Python read.
  const days = [3, 7, 14].find((value) => value === requestedDays) ?? 7;
  // The days compared are what the page is for, so it opens best gain first;
  // the Trophies heading still sorts by trophies now.
  const requestedSort = url.searchParams.get("sort") ?? "net";
  const sort = (
    Object.keys(SORTS).includes(requestedSort) ? requestedSort : "net"
  ) as SortKey;
  const empty = {
    comparison: null,
    days,
    sort,
    notFound: false,
    tooLarge: null,
    error: null,
  };
  const groupId = params.groupId ?? "";
  if (!isCanonicalUuid(groupId)) {
    return data<GroupCompareLoaderData>(
      { ...empty, notFound: true },
      { status: 404, headers: NO_STORE },
    );
  }
  try {
    const { getGroupComparison } = await import("../../services/group-comparison.server");
    const comparison = await getGroupComparison(identity, groupId, days);
    return data<GroupCompareLoaderData>(
      { ...empty, comparison, days },
      { headers: NO_STORE },
    );
  } catch (cause) {
    const { isAccountNotFoundError } = await import("../../server/actions.server");
    if (isAccountNotFoundError(cause)) {
      const { accountSetupPath } = await import("../../server/return-path.server");
      throw redirect(accountSetupPath(url.pathname, url));
    }
    const failure = cause as { status?: number; payload?: unknown };
    const payload = (
      typeof failure.payload === "object" && failure.payload !== null
        ? failure.payload
        : {}
    ) as Record<string, unknown>;
    if (failure.status === 404 && payload.error === "group_not_found") {
      return data<GroupCompareLoaderData>(
        { ...empty, notFound: true },
        { status: 404, headers: NO_STORE },
      );
    }
    if (failure.status === 422 && payload.error === "group_too_large") {
      const detail = typeof payload.detail === "string" ? payload.detail : "";
      return data<GroupCompareLoaderData>(
        { ...empty, tooLarge: detail },
        { status: 422, headers: NO_STORE },
      );
    }
    const { safeWebsiteError } = await import("../../server/errors.server");
    return data<GroupCompareLoaderData>(
      { ...empty, error: safeWebsiteError(cause) },
      { status: 503, headers: NO_STORE },
    );
  }
}

export function headers() {
  return NO_STORE;
}
