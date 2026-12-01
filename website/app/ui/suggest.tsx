import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router";
import {
  loadPlayerSuggestions,
  type PlayerSearchLoaderData,
} from "../lib/player-search-data";
import { possiblePlayerTag } from "../lib/player-tag";
import { ago, num, playerPath, useNow } from "./parts";

export type Suggest = {
  state: "idle" | "busy" | "done" | "error";
  data: PlayerSearchLoaderData | null;
};

/** Players and Clash Lens users matching `query`, read once typing pauses. `retry` reads again. */
export function useSuggestions(query: string, retry = 0): Suggest {
  const [state, setState] = useState<Suggest>({ state: "idle", data: null });
  useEffect(() => {
    const q = query.trim();
    if (q.length < 2) {
      setState({ state: "idle", data: null });
      return;
    }
    const controller = new AbortController();
    // A new query never shows the last one's matches.
    setState({ state: "busy", data: null });
    const timer = setTimeout(() => {
      // Slow, failed or foreign replies answer as Search unavailable.
      void loadPlayerSuggestions(q, controller.signal).then((data) => {
        if (data)
          setState({ state: !data.error && data.search ? "done" : "error", data });
      });
    }, 180);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [query, retry]);
  return state;
}

export type Match = { key: string; href: string; body: ReactNode };

/**
 * The rows under a search box: the typed text as a player tag when it could
 * be one (even when name search fails), then matching players, then users.
 */
export function suggestionMatches(
  data: PlayerSearchLoaderData | null,
  query: string,
  now: number | null,
): Match[] {
  const players = data?.search?.results ?? [];
  const users = data?.search?.users ?? [];
  const tag = possiblePlayerTag(query);
  return [
    ...(tag && !players.some((p) => p.tag === tag)
      ? [
          {
            key: "tag",
            href: playerPath(tag),
            body: (
              <span className="who">
                <span className="who-name">Open {tag}</span>
                <span className="t-tag">Player tag</span>
              </span>
            ),
          },
        ]
      : []),
    ...players.map((p) => ({
      key: p.tag,
      href: playerPath(p.tag),
      body: (
        <>
          <span className="who">
            <span className="who-name">{p.name || p.tag}</span>
            <span className="t-tag ellipsis">
              {p.tag}
              {p.clan ? ` · ${p.clan}` : ""}
            </span>
          </span>
          <span className="t-num search-tr">{num(p.trophies)}</span>
          <span className="t-small search-age">{ago(p.freshness?.observedAt, now)}</span>
        </>
      ),
    })),
    ...users.map((u) => ({
      key: `@${u.username}`,
      href: `/users/${encodeURIComponent(u.username)}`,
      body: (
        <>
          <span className="who">
            <span className="who-name">{u.displayName}</span>
            <span className="t-tag">@{u.username}</span>
          </span>
          <span className="t-small">
            {u.linkedPlayerCount} player{u.linkedPlayerCount === 1 ? "" : "s"}
          </span>
        </>
      ),
    })),
  ];
}

/**
 * A search field with matches under it as you type. Enter alone runs the full
 * search; arrow keys pick a match first. Text typed before the page's scripts
 * start is read once they do.
 */
export function SuggestField({
  id,
  defaultValue = "",
  placeholder,
  autoFocus,
}: {
  id: string;
  defaultValue?: string;
  placeholder: string;
  autoFocus?: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState(defaultValue);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [retry, setRetry] = useState(0);
  const navigate = useNavigate();
  const now = useNow(60_000);
  const result = useSuggestions(open ? query : "", retry);
  const matches =
    result.state === "done" || result.state === "error"
      ? suggestionMatches(result.data, query, now)
      : [];
  const rows = matches.map((m) => m.href);
  const named =
    (result.data?.search?.results.length ?? 0) > 0 ||
    (result.data?.search?.users.length ?? 0) > 0;

  // Typed before hydration: pick it up, once, on the first render in the browser.
  useEffect(() => {
    const typed = input.current?.value ?? "";
    if (typed !== defaultValue) {
      setQuery(typed);
      setOpen(true);
    }
  }, []);
  useEffect(() => setActive(-1), [query]);

  const shown = open && query.trim().length >= 2;
  const listed = shown && rows.length > 0;
  return (
    <div
      className="suggest"
      ref={box}
      onBlur={(e) => {
        if (!box.current?.contains(e.relatedTarget as Node | null)) setOpen(false);
      }}
    >
      <input
        ref={input}
        id={id}
        className="input"
        type="search"
        name="q"
        value={query}
        placeholder={placeholder}
        aria-label="Search players and Clash Lens profiles"
        autoComplete="off"
        spellCheck={false}
        enterKeyHint="search"
        maxLength={100}
        autoFocus={autoFocus}
        aria-controls={listed ? `${id}-list` : undefined}
        aria-activedescendant={
          active >= 0 ? `${id}-m${active}` : listed ? `${id}-all` : undefined
        }
        onChange={(e) => {
          setQuery(e.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" && rows.length) {
            e.preventDefault();
            setOpen(true);
            setActive((a) => Math.min(rows.length - 1, a + 1));
          } else if (e.key === "ArrowUp" && rows.length) {
            e.preventDefault();
            setActive((a) => Math.max(-1, a - 1));
          } else if (e.key === "Escape") {
            setOpen(false);
          } else if (e.key === "Enter" && active >= 0 && rows[active]) {
            e.preventDefault();
            setOpen(false);
            void navigate(rows[active]);
          }
        }}
      />
      {shown ? (
        <div
          id={`${id}-matches`}
          className="suggest-pop search-dropdown"
          // Keeps the field focused through a tap, so the list doesn't close
          // before a phone delivers the tap to the player.
          onMouseDown={(e) => e.preventDefault()}
          role="region"
          aria-label="Player and profile search suggestions"
          aria-busy={result.state === "busy"}
        >
          {result.state === "error" ? (
            <p className="search-hint">
              Search unavailable.{" "}
              <button
                type="button"
                className="link-btn"
                onClick={() => setRetry(retry + 1)}
              >
                Try again
              </button>
            </p>
          ) : result.state === "done" && !named ? (
            <p className="search-hint">
              No tracked player matches. Enter checks the game.
            </p>
          ) : result.state !== "done" ? (
            <p className="search-hint">Searching…</p>
          ) : null}
          {listed ? (
            <div id={`${id}-list`} role="listbox" aria-label="Matches">
              {/* What Enter opens, shown picked until the arrow keys pick a player. */}
              <Link
                id={`${id}-all`}
                role="option"
                aria-selected={active === -1}
                className="search-hit search-all"
                to={`/search?q=${encodeURIComponent(query.trim())}`}
                onClick={() => setOpen(false)}
              >
                Every result for “{query.trim()}”
              </Link>
              {matches.map((m, i) => (
                <Link
                  key={m.key}
                  id={`${id}-m${i}`}
                  role="option"
                  aria-selected={i === active}
                  className="search-hit"
                  to={m.href}
                  onClick={() => setOpen(false)}
                >
                  {m.body}
                </Link>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
