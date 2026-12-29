export interface SeasonFinalsRef {
  seasonId: string;
  seasonStart: string;
  seasonEnd: string;
  published: boolean;
}

export interface SeasonFinals {
  /** Newest published Season first, back to the oldest the lists cover. */
  seasons: SeasonFinalsRef[];
  season: SeasonFinalsRef | null;
  lastRank: number;
  page: number;
  pageCount: number;
  entries: {
    rank: number;
    tag: string;
    name: string | null;
    trophies: number;
    /** False when opening the player's page would look them up in the game. */
    hasPage: boolean;
  }[];
}

export interface MyFinish {
  tag: string;
  name: string | null;
  /** Null when the published list does not hold this player, for any reason. */
  finish: { rank: number; trophies: number } | null;
}
