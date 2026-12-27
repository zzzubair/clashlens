import { parseCalendar } from "./calendar";
import type { Calendar } from "./contracts";
/**
 * Response contracts for the private Python account API.
 *
 * The field shapes and error codes below mirror the exact payloads produced by
 * python/src/clashlens/api.py and python/src/clashlens/api_db.py. Do not invent
 * fields; a payload that does not validate is rejected as malformed.
 */

import type { PlayerLookup } from "./contracts";
import { parseLeftLegendI, type LeftLegendI } from "./left-legend";
import { normalizePlayerTag } from "./player-tag";

export interface ClashLensAccount {
  username: string;
  displayName: string;
  preferences: Record<string, unknown>;
  providers: string[];
}

export interface VerifiedPlayer {
  tag: string;
  name: string | null;
}

export interface AccountSummary {
  username: string;
  displayName: string;
  verifiedPlayers: VerifiedPlayer[];
  defaultPlayer: string | null;
  /** The default player once the default player is unlinked, if any. */
  nextDefaultPlayer: string | null;
}

export interface PrivateGroup {
  groupId: string;
  name: string;
  tags: string[];
}

export type GroupPlayerState =
  | "tracking"
  | "checking"
  | "not_found"
  | "not_in_legend"
  | "uncertain"
  | "failed"
  | "unknown";

export interface GroupPlayer {
  tag: string;
  name: string | null;
  trophies: number | null;
  seasonResetPending: boolean;
  state: GroupPlayerState;
}

export interface ListedGroup extends PrivateGroup {
  players: GroupPlayer[];
  /** When the group was made; the dashboard shows the first one made. */
  createdAt?: string | null;
}

export interface GroupLimits {
  max_groups: number;
  max_players: number;
  comparison_days: number[];
}
export function parseGroupLimits(value: unknown): GroupLimits | null {
  if (
    !isRecord(value) ||
    typeof value.max_groups !== "number" ||
    !Number.isSafeInteger(value.max_groups) ||
    value.max_groups < 1 ||
    typeof value.max_players !== "number" ||
    !Number.isSafeInteger(value.max_players) ||
    value.max_players < 1 ||
    !Array.isArray(value.comparison_days) ||
    value.comparison_days.length === 0 ||
    !value.comparison_days.every(
      (day) => typeof day === "number" && Number.isSafeInteger(day) && day > 0,
    )
  )
    return null;
  return {
    max_groups: value.max_groups,
    max_players: value.max_players,
    comparison_days: value.comparison_days,
  };
}
export interface PreviewPlayer extends GroupPlayer {
  you: boolean;
  today: number | null;
  net: number | null;
  days: (number | null)[];
}

export interface GroupList {
  previews?: { dayStarts: string[]; players: PreviewPlayer[] };
  limits: GroupLimits;
  calendar: Calendar;
  groups: ListedGroup[];
  /** The Season the trophies were read in: its first Reset, in Unix seconds. */
  season: string;
}

export interface GroupDeleteResult {
  groupId: string;
  deleted: boolean;
}

/**
 * One linked player on a public profile. Trophies and today come from the
 * player's last accepted profile, and stay null while a `reason` explains a
 * newer one.
 */
export interface LinkedPlayerCard extends VerifiedPlayer {
  clan: string | null;
  state: PlayerLookup["state"];
  reason: NonNullable<PlayerLookup["reason"]> | null;
  trophies: number | null;
  seasonResetPending: boolean;
  rank: number | null;
  /** League its newest saved profile names; shown when it has no rank. */
  league: string | null;
  /** Today's battles so far; `net` only once every one is recorded. */
  today: { net: number | null; attacks: number | null; defenses: number | null } | null;
  /** This Season's Legend I part, for a player who left it. */
  leftLegendI?: LeftLegendI | null;
}

export interface PublicUser {
  username: string;
  displayName: string;
  verifiedPlayers: LinkedPlayerCard[];
  /** The request's Legend day, which bounds the cards' today numbers. */
  calendar: Calendar;
}

export interface PublicUserResult {
  username: string;
  displayName: string;
  linkedPlayerCount: number;
}

export function mapPublicUserResults(value: unknown): PublicUserResult[] | null {
  if (!Array.isArray(value)) return null;
  const users: PublicUserResult[] = [];
  for (const item of value) {
    if (
      !isRecord(item) ||
      !isString(item.username) ||
      !/^[a-z][a-z0-9_]{2,31}$/.test(item.username) ||
      !isString(item.display_name) ||
      item.display_name.length === 0 ||
      !Number.isSafeInteger(item.linked_player_count) ||
      (item.linked_player_count as number) < 0
    )
      return null;
    users.push({
      username: item.username,
      displayName: item.display_name,
      linkedPlayerCount: item.linked_player_count as number,
    });
  }
  return users;
}

export type VerificationStatus =
  | "linked"
  | "already_linked"
  | "invalid_token"
  | "verification_unavailable"
  | "support_required"
  | "in_progress";

export interface VerificationResult {
  status: VerificationStatus;
  /**
   * Canonical player tag. The Python API omits it for the in_progress replay
   * outcome (202), so it is optional only for that status.
   */
  tag?: string;
  verificationRequestId?: string;
}

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isString(value: unknown): value is string {
  return typeof value === "string";
}

function isNullableString(value: unknown): value is string | null {
  return value === null || isString(value);
}

function isCanonicalTag(value: unknown): value is string {
  return isString(value) && normalizePlayerTag(value) === value;
}

interface AccountPayload {
  username: string;
  display_name: string;
  preferences: Record<string, unknown>;
  providers: string[];
}

function asAccountPayload(value: unknown): AccountPayload | null {
  if (!isRecord(value)) return null;
  const { username, display_name, preferences, providers } = value;
  if (
    !isString(username) ||
    username.length === 0 ||
    !isString(display_name) ||
    display_name.length === 0 ||
    !isRecord(preferences) ||
    !Array.isArray(providers) ||
    !providers.every(isString)
  ) {
    return null;
  }
  return { username, display_name, preferences, providers: [...providers] };
}

export function mapAccount(value: unknown): ClashLensAccount | null {
  const payload = asAccountPayload(value);
  if (payload === null) return null;
  return {
    username: payload.username,
    displayName: payload.display_name,
    preferences: payload.preferences,
    providers: payload.providers,
  };
}

function asVerifiedPlayer(value: unknown): VerifiedPlayer | null {
  if (!isRecord(value) || !isCanonicalTag(value.tag) || !isNullableString(value.name)) {
    return null;
  }
  return { tag: value.tag, name: value.name };
}

interface NamePayload {
  username: string;
  display_name: string;
  verified_players: VerifiedPlayer[];
}

function asNamePayload(value: unknown): NamePayload | null {
  if (!isRecord(value)) return null;
  const { username, display_name, verified_players } = value;
  if (
    !isString(username) ||
    username.length === 0 ||
    !isString(display_name) ||
    display_name.length === 0 ||
    !Array.isArray(verified_players)
  ) {
    return null;
  }
  const players: VerifiedPlayer[] = [];
  for (const entry of verified_players) {
    const player = asVerifiedPlayer(entry);
    if (player === null) return null;
    players.push(player);
  }
  return { username, display_name, verified_players: players };
}

export function mapSummary(value: unknown): AccountSummary | null {
  const payload = asNamePayload(value);
  if (payload === null || !isRecord(value)) return null;
  const { default_player: chosen, next_default_player: next } = value;
  for (const tag of [chosen, next]) {
    if (tag !== null && tag !== undefined && !isString(tag)) return null;
  }
  const tags = payload.verified_players.map((player) => player.tag);
  return {
    username: payload.username,
    displayName: payload.display_name,
    verifiedPlayers: payload.verified_players,
    defaultPlayer: isString(chosen) && tags.includes(chosen) ? chosen : null,
    nextDefaultPlayer: isString(next) && tags.includes(next) ? next : null,
  };
}

interface GroupPayload {
  group_id: string;
  name: string;
  tags: string[];
}

function asGroupPayload(value: unknown): GroupPayload | null {
  if (!isRecord(value)) return null;
  const { group_id, name, tags } = value;
  if (
    !isString(group_id) ||
    !UUID_PATTERN.test(group_id) ||
    !isString(name) ||
    name.length === 0 ||
    !Array.isArray(tags) ||
    !tags.every(isCanonicalTag)
  ) {
    return null;
  }
  return { group_id, name, tags: [...tags] };
}

const GROUP_PLAYER_STATES: readonly GroupPlayerState[] = [
  "tracking",
  "checking",
  "not_found",
  "not_in_legend",
  "uncertain",
  "failed",
  "unknown",
];

export function mapGroupPlayer(value: unknown): GroupPlayer | null {
  if (!isRecord(value)) return null;
  const { tag, name, trophies, state, season_reset_pending } = value;
  if (
    !isCanonicalTag(tag) ||
    !(name === null || isString(name)) ||
    !(trophies === null || (Number.isSafeInteger(trophies) && Number(trophies) >= 0)) ||
    !(season_reset_pending === undefined || typeof season_reset_pending === "boolean") ||
    !GROUP_PLAYER_STATES.includes(state as GroupPlayerState)
  ) {
    return null;
  }
  return {
    tag,
    name: name as string | null,
    trophies: trophies as number | null,
    seasonResetPending: season_reset_pending === true,
    state: state as GroupPlayerState,
  };
}

export function mapGroups(value: unknown): GroupList | null {
  if (
    !isRecord(value) ||
    !Array.isArray(value.groups) ||
    !(typeof value.season === "string" && /^\d+$/.test(value.season))
  ) {
    return null;
  }
  const groups: ListedGroup[] = [];
  for (const entry of value.groups) {
    const payload = asGroupPayload(entry);
    if (
      payload === null ||
      !isRecord(entry) ||
      !Array.isArray(entry.players) ||
      !(
        entry.created_at === undefined ||
        (isString(entry.created_at) && Number.isFinite(Date.parse(entry.created_at)))
      )
    ) {
      return null;
    }
    const players = entry.players.map(mapGroupPlayer);
    if (players.some((player) => player === null)) return null;
    groups.push({
      groupId: payload.group_id,
      name: payload.name,
      tags: payload.tags,
      players: players as GroupPlayer[],
      createdAt: (entry.created_at as string | undefined) ?? null,
    });
  }
  const calendar = parseCalendar(value.calendar);
  if (calendar === null) return null;
  const limits = parseGroupLimits(value.limits);
  if (!limits) return null;
  const result: GroupList = { groups, season: value.season, calendar, limits };
  const previews = value.previews;
  if (previews === undefined) return result;
  if (
    !isRecord(previews) ||
    !Array.isArray(previews.day_starts) ||
    previews.day_starts.length !== 7 ||
    !previews.day_starts.every(
      (day) => isString(day) && Number.isFinite(Date.parse(day)),
    ) ||
    !Array.isArray(previews.players)
  ) {
    return null;
  }
  const players: PreviewPlayer[] = [];
  for (const row of previews.players) {
    const player = mapGroupPlayer(row);
    if (
      !player ||
      !isRecord(row) ||
      typeof row.you !== "boolean" ||
      !isNullableInteger(row.today) ||
      !isNullableInteger(row.net) ||
      !Array.isArray(row.days) ||
      row.days.length !== 7 ||
      !row.days.every(isNullableInteger)
    ) {
      return null;
    }
    players.push({
      ...player,
      you: row.you,
      today: row.today,
      net: row.net,
      days: row.days,
    });
  }
  result.previews = { dayStarts: previews.day_starts, players };
  return result;
}

export function mapGroupResult(value: unknown): PrivateGroup | null {
  const payload = asGroupPayload(value);
  if (payload === null) return null;
  return { groupId: payload.group_id, name: payload.name, tags: payload.tags };
}

export function mapGroupDeleteResult(value: unknown): GroupDeleteResult | null {
  if (
    !isRecord(value) ||
    typeof value.deleted !== "boolean" ||
    !isString(value.group_id) ||
    !UUID_PATTERN.test(value.group_id)
  ) {
    return null;
  }
  return { groupId: value.group_id, deleted: value.deleted };
}

export function mapPublicUser(value: unknown): PublicUser | null {
  const payload = asNamePayload(value);
  if (payload === null || !isRecord(value) || !Array.isArray(value.verified_players)) {
    return null;
  }
  const cards: LinkedPlayerCard[] = [];
  for (const [index, entry] of value.verified_players.entries()) {
    const card = asLinkedPlayerCard(entry, payload.verified_players[index]);
    if (card === null) return null;
    cards.push(card);
  }
  const calendar = parseCalendar(value.calendar);
  if (calendar === null) return null;
  return {
    username: payload.username,
    displayName: payload.display_name,
    verifiedPlayers: cards,
    calendar,
  };
}

export function mapLinkedPlayerCard(value: unknown): LinkedPlayerCard | null {
  const player = asVerifiedPlayer(value);
  return player === null ? null : asLinkedPlayerCard(value, player);
}

const LOOKUP_STATES: readonly PlayerLookup["state"][] = [
  "unknown",
  "checking",
  "tracking",
  "not_found",
  "not_in_legend",
  "uncertain",
  "failed",
];
const LOOKUP_REASONS: readonly NonNullable<PlayerLookup["reason"]>[] = [
  "pending",
  "no_legend_battles",
  "season_unconfirmed",
  "unknown_tier",
  "profile_rejected",
];

function isNullableCount(value: unknown): value is number | null {
  return value === null || (Number.isSafeInteger(value) && (value as number) >= 0);
}

function isNullableInteger(value: unknown): value is number | null {
  return value === null || Number.isSafeInteger(value);
}

function asLinkedPlayerCard(
  value: unknown,
  player: VerifiedPlayer,
): LinkedPlayerCard | null {
  if (!isRecord(value)) return null;
  const { clan, state, reason, trophies, season_reset_pending, rank, today } = value;
  const league = value.league ?? null;
  if (
    !isNullableString(clan) ||
    !isNullableString(league) ||
    !LOOKUP_STATES.includes(state as PlayerLookup["state"]) ||
    (reason !== null &&
      !LOOKUP_REASONS.includes(reason as NonNullable<PlayerLookup["reason"]>)) ||
    !isNullableCount(trophies) ||
    typeof season_reset_pending !== "boolean" ||
    !(rank === null || (Number.isSafeInteger(rank) && (rank as number) > 0)) ||
    !(
      today === null ||
      (isRecord(today) &&
        isNullableInteger(today.net) &&
        isNullableCount(today.attacks) &&
        isNullableCount(today.defenses))
    )
  ) {
    return null;
  }
  return {
    ...player,
    clan,
    state: state as PlayerLookup["state"],
    reason: reason as LinkedPlayerCard["reason"],
    trophies,
    seasonResetPending: season_reset_pending,
    rank: rank as number | null,
    league,
    today:
      today === null
        ? null
        : {
            net: today.net as number | null,
            attacks: today.attacks as number | null,
            defenses: today.defenses as number | null,
          },
    leftLegendI: parseLeftLegendI(value.left_legend_i),
  };
}

const VERIFICATION_STATUSES: readonly VerificationStatus[] = [
  "linked",
  "already_linked",
  "invalid_token",
  "verification_unavailable",
  "support_required",
  "in_progress",
];

export function mapVerificationResult(value: unknown): VerificationResult | null {
  if (!isRecord(value)) return null;
  const { status, tag } = value;
  if (
    !isString(status) ||
    !VERIFICATION_STATUSES.includes(status as VerificationStatus)
  ) {
    return null;
  }
  if (status !== "in_progress" && !isCanonicalTag(tag)) return null;
  if (status === "in_progress" && tag !== undefined && !isCanonicalTag(tag)) return null;
  const result: VerificationResult = { status: status as VerificationStatus };
  if (isCanonicalTag(tag)) result.tag = tag;
  const requestId = value.verification_request_id;
  if (isString(requestId) && UUID_PATTERN.test(requestId)) {
    result.verificationRequestId = requestId;
  }
  return result;
}
