export type OverlaySettingKey =
  | "w"
  | "h"
  | "x"
  | "y"
  | "cw"
  | "ch"
  | "fit"
  | "text"
  | "bg"
  | "font"
  | "show"
  | "popup"
  | "demo"
  | "snap";

export interface OverlaySettings extends Partial<Record<OverlaySettingKey, string>> {
  [key: string]: string | undefined;
}

export interface OverlayAccount {
  settingsContract: OverlaySettingsContract;
  link: string;
  settings: OverlaySettings;
  version: number;
  tag: string | null;
  players: Array<{ tag: string; name: string | null; league: string | null }>;
}

export interface OverlayLink {
  settingsContract: OverlaySettingsContract;
  settings: OverlaySettings;
  version: number;
  tag: string | null;
}

export interface OverlayLinkUpdate {
  settingsContract?: OverlaySettingsContract;
  settings: OverlaySettings;
  version: number;
  tag: string | null;
}

export interface OverlayBattle {
  id: string;
  kind: "attack" | "defense";
  at: string;
  stars: number;
  destruction: number;
  trophies: number;
  opponent: string | null;
}

export interface OverlayPlayer {
  tag: string;
  state: "legend" | "not_in_legend" | "uncertain" | "missing";
  name?: string;
  trophies?: number;
  profileReadAt?: string;
  rank?: number;
  day?: {
    number: number | null;
    of: number;
    gained: number | null;
    lost: number | null;
    net: number | null;
    battles: OverlayBattle[];
  };
}

export interface OverlaySettingsContract {
  choices: Record<string, string[]>;
  numeric_keys: string[];
  numeric_max: number;
  parts: string[];
  defaults: OverlaySettings;
}
export function parseSettingsContract(value: unknown): OverlaySettingsContract | null {
  if (
    !isRecord(value) ||
    !isRecord(value.choices) ||
    !Array.isArray(value.numeric_keys) ||
    !value.numeric_keys.every((key) => typeof key === "string") ||
    typeof value.numeric_max !== "number" ||
    !Number.isSafeInteger(value.numeric_max) ||
    value.numeric_max < 1 ||
    !Array.isArray(value.parts) ||
    !value.parts.every((key) => typeof key === "string")
  )
    return null;
  const defaults = settingsOf(value.defaults);
  const choices: Record<string, string[]> = {};
  for (const [key, values] of Object.entries(value.choices)) {
    if (!Array.isArray(values) || !values.every((item) => typeof item === "string"))
      return null;
    choices[key] = values;
  }
  if (
    !defaults ||
    !["w", "h", "x", "y", "cw", "ch", "text", "bg", "fit", "snap"].every(
      (key) => typeof defaults[key] === "string",
    ) ||
    !["text", "bg", "fit", "font"].every(
      (key) => Array.isArray(choices[key]) && choices[key].length > 0,
    ) ||
    value.parts.length === 0 ||
    !["text", "bg", "fit"].every((key) => {
      const fallback = defaults[key];
      return typeof fallback === "string" && choices[key].includes(fallback);
    })
  )
    return null;
  return {
    choices,
    numeric_keys: value.numeric_keys,
    numeric_max: value.numeric_max,
    parts: value.parts,
    defaults,
  };
}

export const OVERLAY_FONTS = {
  clashlens: "Clash Lens",
  clean: "Clean",
  esports: "Esports",
  tech: "Tech",
  arcade: "Arcade",
} as const;

export const SETTINGS_POLL_MS = 3_000;
export const PLAYER_POLL_MS = 20_000;

const LINK_ID = /^[A-Za-z0-9_-]{22}$/;

export function isOverlayLinkId(value: unknown): value is string {
  return typeof value === "string" && LINK_ID.test(value);
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function settingsOf(value: unknown): OverlaySettings | null {
  if (!isRecord(value)) return null;
  const out: OverlaySettings = {};
  for (const [key, item] of Object.entries(value)) {
    if (typeof item !== "string") return null;
    out[key] = item;
  }
  return out;
}

export function parseOverlayLinkUpdate(payload: unknown): OverlayLinkUpdate | null {
  if (!isRecord(payload) || payload.kind !== "obs-overlay-link") return null;
  const settings = settingsOf(payload.settings);
  if (
    settings === null ||
    !Number.isInteger(payload.version) ||
    !(payload.tag === null || typeof payload.tag === "string")
  )
    return null;
  if (payload.settings_contract !== undefined) {
    const settingsContract = parseSettingsContract(payload.settings_contract);
    if (settingsContract === null) return null;
    return {
      settingsContract,
      settings,
      version: payload.version as number,
      tag: payload.tag,
    };
  }
  return {
    settings,
    version: payload.version as number,
    tag: payload.tag,
  };
}

export function parseOverlayLink(payload: unknown): OverlayLink | null {
  const parsed = parseOverlayLinkUpdate(payload);
  if (parsed === null || parsed.settingsContract === undefined) return null;
  return { ...parsed, settingsContract: parsed.settingsContract };
}

const OVERLAY_STATES = new Set(["legend", "not_in_legend", "uncertain", "missing"]);

export function parseOverlayPlayer(payload: unknown): OverlayPlayer | null {
  if (
    !isRecord(payload) ||
    payload.kind !== "obs-overlay-player" ||
    typeof payload.tag !== "string" ||
    typeof payload.state !== "string" ||
    !OVERLAY_STATES.has(payload.state) ||
    typeof payload.name !== "string" ||
    typeof payload.trophies !== "number" ||
    !Number.isInteger(payload.trophies) ||
    typeof payload.profile_read_at !== "string" ||
    !(
      payload.rank === null ||
      payload.rank === undefined ||
      (typeof payload.rank === "number" &&
        Number.isInteger(payload.rank) &&
        payload.rank >= 1)
    )
  )
    return null;

  const out: OverlayPlayer = {
    tag: payload.tag,
    state: payload.state as OverlayPlayer["state"],
    name: payload.name,
    trophies: payload.trophies,
    profileReadAt: payload.profile_read_at,
  };
  if (typeof payload.rank === "number") out.rank = payload.rank;

  if (payload.day !== null && payload.day !== undefined) {
    if (
      !isRecord(payload.day) ||
      !(payload.day.number === null || Number.isInteger(payload.day.number)) ||
      !Number.isInteger(payload.day.of) ||
      !(payload.day.gained === null || Number.isInteger(payload.day.gained)) ||
      !(payload.day.lost === null || Number.isInteger(payload.day.lost)) ||
      !(payload.day.net === null || Number.isInteger(payload.day.net)) ||
      !Array.isArray(payload.day.battles)
    )
      return null;
    const battles: OverlayBattle[] = [];
    for (const item of payload.day.battles) {
      if (
        !isRecord(item) ||
        typeof item.id !== "string" ||
        (item.kind !== "attack" && item.kind !== "defense") ||
        typeof item.at !== "string" ||
        !Number.isInteger(item.stars) ||
        !Number.isInteger(item.destruction) ||
        !Number.isInteger(item.trophies) ||
        !(item.opponent === null || typeof item.opponent === "string")
      )
        return null;
      battles.push({
        id: item.id,
        kind: item.kind,
        at: item.at,
        stars: item.stars as number,
        destruction: item.destruction as number,
        trophies: item.trophies as number,
        opponent: item.opponent,
      });
    }
    out.day = {
      number: payload.day.number as number | null,
      of: payload.day.of as number,
      gained: payload.day.gained as number | null,
      lost: payload.day.lost as number | null,
      net: payload.day.net as number | null,
      battles,
    };
  }
  return out;
}

export function parseOverlayAccount(payload: unknown): OverlayAccount | null {
  if (!isRecord(payload) || payload.kind !== "obs-overlay") return null;
  const link = parseOverlayLink({ ...payload, kind: "obs-overlay-link" });
  if (link === null || !isOverlayLinkId(payload.link) || !Array.isArray(payload.players))
    return null;
  const players = [];
  for (const player of payload.players) {
    if (
      !isRecord(player) ||
      typeof player.tag !== "string" ||
      !(player.name === null || typeof player.name === "string") ||
      !(player.league === null || typeof player.league === "string")
    )
      return null;
    players.push({ tag: player.tag, name: player.name, league: player.league });
  }
  return { ...link, link: payload.link, players };
}
