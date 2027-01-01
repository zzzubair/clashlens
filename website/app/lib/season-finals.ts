export interface SeasonFinalsRef {
  seasonId: string;
  seasonStart: string;
  seasonEnd: string;
  published: boolean;
}

export interface SeasonFinalsSearch {
  hasMore: boolean;
  results: { rank: number; tag: string; name: string | null; trophies: number }[];
}

export interface SeasonFinals {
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
    hasPage: boolean;
  }[];
  search: SeasonFinalsSearch | null;
}

export interface MyFinish {
  tag: string;
  name: string | null;
  finish: { rank: number; trophies: number } | null;
}
