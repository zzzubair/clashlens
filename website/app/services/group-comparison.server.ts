import {
  mapGroupComparison,
  type ComparisonDays,
  type GroupComparison,
} from "../lib/group-comparison";
import { isCanonicalUuid } from "../lib/validation";
import { type LoginIdentity } from "../server/auth.server";
import { isRecord, PythonApiError } from "./python-response.server";
import { requestJson } from "./python-transport.server";

export async function getGroupComparison(
  identity: LoginIdentity,
  groupId: string,
  days: ComparisonDays,
): Promise<GroupComparison> {
  if (!isCanonicalUuid(groupId)) {
    throw new PythonApiError(400, { error: "invalid_input" });
  }
  const payload = await requestJson<unknown>(
    `/v1/account/groups/${groupId}/comparison?days=${days}`,
    { method: "GET", identity: identity },
  );
  const comparison = mapGroupComparison(payload);
  if (comparison === null || comparison.groupId !== groupId || comparison.days !== days) {
    throw new PythonApiError(502, { error: "malformed" });
  }
  return comparison;
}

export async function getGroupComparisons(
  identity: LoginIdentity,
  groupIds: string[],
  days: ComparisonDays,
): Promise<Map<string, GroupComparison>> {
  if (groupIds.length === 0) return new Map();
  try {
    return await readTogether(identity, days);
  } catch {
    const alone = await Promise.all(
      groupIds.map((groupId) =>
        getGroupComparison(identity, groupId, days).catch(() => null),
      ),
    );
    return new Map(
      alone.flatMap((comparison) =>
        comparison === null ? [] : [[comparison.groupId, comparison] as const],
      ),
    );
  }
}

async function readTogether(
  identity: LoginIdentity,
  days: ComparisonDays,
): Promise<Map<string, GroupComparison>> {
  const payload = await requestJson<unknown>(`/v1/account/comparisons?days=${days}`, {
    method: "GET",
    identity,
  });
  if (
    !isRecord(payload) ||
    payload.kind !== "group-comparisons" ||
    payload.days !== days ||
    !Array.isArray(payload.players) ||
    !Array.isArray(payload.groups)
  ) {
    throw new PythonApiError(502, { error: "malformed" });
  }
  const players = new Map(
    payload.players.filter(isRecord).map((player) => [player.tag, player] as const),
  );
  const comparisons = new Map<string, GroupComparison>();
  for (const group of payload.groups) {
    const comparison =
      isRecord(group) && Array.isArray(group.players)
        ? mapGroupComparison({
            ...payload,
            ...group,
            kind: "group-comparison",
            players: group.players.map((entry: unknown) => {
              if (!Array.isArray(entry)) return null;
              const [tag, in_group, vs_group] = entry;
              const facts = players.get(tag);
              return facts && { ...facts, in_group, vs_group };
            }),
          })
        : null;
    if (comparison !== null) comparisons.set(comparison.groupId, comparison);
  }
  return comparisons;
}
