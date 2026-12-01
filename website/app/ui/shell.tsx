import { useEffect, useRef, useState, type FormEvent } from "react";
import { Form, Link, useLocation, useNavigate, useNavigation } from "react-router";
import type { RootLoaderData } from "../lib/root-data";
import { DISCORD_INVITE_URL } from "../lib/discord";
import { Icon } from "./icons";
import { IconButton, num, playerPath, ago, useNow } from "./parts";
import { useSuggestions } from "./suggest";

const THEME_KEY = "clashlens-theme";
const DARK_QUERY = "(prefers-color-scheme: dark)";
const BAR = { light: "#2f95dc", dark: "#0a1f3a" };

export const themeScript = `(() => {
  let saved;
  try { saved = localStorage.getItem("${THEME_KEY}"); } catch {}
  const dark = saved === "dark" || saved === "light" ? saved === "dark" : matchMedia("${DARK_QUERY}").matches;
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", dark ? "${BAR.dark}" : "${BAR.light}");
})();`;

function applyTheme(dark: boolean) {
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document
    .querySelector('meta[name="theme-color"]')
    ?.setAttribute("content", dark ? BAR.dark : BAR.light);
}

function ThemeButton() {
  const [dark, setDark] = useState(false);
  useEffect(() => {
    const media = matchMedia(DARK_QUERY);
    const sync = () => {
      let saved: string | null = null;
      try {
        saved = localStorage.getItem(THEME_KEY);
      } catch {
        /* storage off */
      }
      const next =
        saved === "dark" || saved === "light" ? saved === "dark" : media.matches;
      applyTheme(next);
      setDark(next);
    };
    sync();
    media.addEventListener("change", sync);
    return () => media.removeEventListener("change", sync);
  }, []);
  const label = dark ? "Switch to day sky" : "Switch to night sky";
  return (
    <IconButton
      icon={dark ? "sun" : "moon"}
      label={label}
      tipSide="left"
      onClick={() => {
        const next = !dark;
        try {
          localStorage.setItem(THEME_KEY, next ? "dark" : "light");
        } catch {
          /* storage off */
        }
        applyTheme(next);
        setDark(next);
      }}
    />
  );
}

type NavItem = { to: string; label: string; match: (path: string) => boolean };

function navItems(data: RootLoaderData | undefined): NavItem[] {
  const items: NavItem[] = [
    {
      to: "/leaderboards/tracked?view=live&page=1",
      label: "Rankings",
      match: (p) => p.startsWith("/leaderboards"),
    },
    {
      to: "/analytics/armies",
      label: "Armies",
      match: (p) => p.startsWith("/analytics"),
    },
  ];
  if (data?.crewsEnabled)
    items.push({ to: "/crews", label: "Crews", match: (p) => p.startsWith("/crews") });
  items.push({
    to: "/account/watchlists",
    label: "Watchlists",
    match: (p) => p.startsWith("/account/watchlists"),
  });
  return items;
}

/** Sign in comes back to this page; from Create account it passes on where the Clasher was going. */
export function signInPath(pathname: string, search: string): string {
  const params = new URLSearchParams(search);
  if (pathname === "/signup") {
    const next = params.get("returnPath");
    return next ? `/login?returnPath=${encodeURIComponent(next)}` : "/login";
  }
  // The notes a sign-out leaves on the address are not part of where to come back to.
  params.delete("saved");
  params.delete("logout");
  const rest = params.toString();
  return `/login?returnPath=${encodeURIComponent(pathname + (rest ? `?${rest}` : ""))}`;
}

function AccountMenu({ data }: { data: RootLoaderData | undefined }) {
  const location = useLocation();
  const ref = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.open = false;
  }, [location.pathname]);
  if (!data?.loggedIn) {
    if (location.pathname === "/login") return null;
    return (
      <Link
        className="btn btn-sm bar-signin"
        to={signInPath(location.pathname, location.search)}
      >
        Sign in
      </Link>
    );
  }
  return (
    <details className="pop" ref={ref}>
      <summary
        className="icon-btn"
        aria-label={`Account: ${data.accountLabel ?? "you"}`}
        data-tip="Account"
        data-tip-side="left"
      >
        <Icon name="user" />
      </summary>
      <div className="pop-panel">
        <p className="menu-who">
          <span className="t-heading ellipsis">
            {data.accountLabel ?? "Your account"}
          </span>
          {data.accountUsername ? (
            <span className="t-tag">@{data.accountUsername}</span>
          ) : null}
        </p>
        <Link
          to={
            data.accountUsername
              ? `/users/${encodeURIComponent(data.accountUsername)}`
              : "/account"
          }
        >
          Your profile
        </Link>
        <Link to="/account/discord-alerts">Discord alerts</Link>
        <Link to="/account/obs-overlay">Stream overlay</Link>
        <Link to="/account/settings">Settings</Link>
        <Form method="post" action="/logout">
          <input
            type="hidden"
            name="idempotencyKey"
            value={data.logoutIdempotencyKey ?? ""}
          />
          <button className="menu-row" type="submit">
            Sign out
          </button>
        </Form>
      </div>
    </details>
  );
}

/** The search palette: one field for a name, tag or Clash Lens user. */
function SearchDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  // No match is picked until the arrow keys pick one: Enter alone runs the full search.
  const [active, setActive] = useState(-1);
  const navigate = useNavigate();
  const now = useNow(60_000);
  const result = useSuggestions(query);
  const players = result.data?.search?.results ?? [];
  const users = result.data?.search?.users ?? [];
  const rows: Array<{ href: string; key: string }> = [
    ...players.map((p) => ({ href: playerPath(p.tag), key: p.tag })),
    ...users.map((u) => ({
      href: `/users/${encodeURIComponent(u.username)}`,
      key: `@${u.username}`,
    })),
  ];

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      // Each opening starts empty.
      setQuery("");
      dialog.showModal();
      setTimeout(() => input.current?.focus(), 0);
    } else if (!open && dialog.open) dialog.close();
  }, [open]);
  useEffect(() => setActive(-1), [query]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const pick = active >= 0 ? rows[active] : undefined;
    onClose();
    if (pick && result.state === "done") navigate(pick.href);
    else if (query.trim()) navigate(`/search?q=${encodeURIComponent(query.trim())}`);
  };

  return (
    <dialog
      ref={ref}
      className="sheet search-sheet"
      aria-label="Find a player"
      onClose={onClose}
      onClick={(e) => {
        if (e.target === ref.current) onClose();
      }}
    >
      <form className="search-row" role="search" onSubmit={submit} action="/search">
        <input
          ref={input}
          className="search-input"
          name="q"
          type="search"
          autoComplete="off"
          spellCheck={false}
          placeholder="Name, #TAG or @user"
          aria-label="Name, player tag or Clash Lens user"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") {
              e.preventDefault();
              setActive((a) => Math.min(rows.length - 1, a + 1));
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              setActive((a) => Math.max(-1, a - 1));
            } else if (e.key === "Escape") {
              // One Escape closes the search, rather than first clearing the field.
              e.preventDefault();
              onClose();
            }
          }}
          aria-controls={rows.length ? "search-results-list" : undefined}
          aria-activedescendant={
            active >= 0 && rows[active]
              ? `sr-${active}`
              : rows.length
                ? "sr-all"
                : undefined
          }
        />
        <IconButton icon="close" label="Close search" tipSide="left" onClick={onClose} />
      </form>
      <div
        id="search-results"
        className="search-results search-dropdown"
        aria-busy={result.state === "busy"}
      >
        {query.trim().length < 2 ? (
          <p className="search-hint t-small">Type two letters, a #TAG, or @user.</p>
        ) : result.state === "error" ? (
          <p className="search-hint">
            Search is not answering. Press Enter to try the full search.
          </p>
        ) : rows.length === 0 && result.state === "done" ? (
          <p className="search-hint">
            No tracked player matches. Press Enter to check the game.
          </p>
        ) : (
          <div id="search-results-list" role="listbox" aria-label="Matches">
            {/* What Enter opens, shown picked until the arrow keys pick a player. */}
            <Link
              id="sr-all"
              role="option"
              aria-selected={active === -1}
              className="search-hit search-all"
              to={`/search?q=${encodeURIComponent(query.trim())}`}
              onClick={onClose}
              onMouseEnter={() => setActive(-1)}
            >
              Every result for “{query.trim()}”
            </Link>
            {players.map((p, i) => (
              <Link
                key={p.tag}
                id={`sr-${i}`}
                role="option"
                aria-selected={i === active}
                className="search-hit"
                to={playerPath(p.tag)}
                onClick={onClose}
                onMouseEnter={() => setActive(i)}
              >
                <span className="who">
                  <span className="who-name">{p.name || p.tag}</span>
                  <span className="t-tag ellipsis">
                    {p.tag}
                    {p.clan ? ` · ${p.clan}` : ""}
                  </span>
                </span>
                <span className="t-num search-tr">{num(p.trophies)}</span>
                <span className="t-small search-age">
                  {ago(p.freshness?.observedAt, now)}
                </span>
              </Link>
            ))}
            {users.map((u, j) => {
              const i = players.length + j;
              return (
                <Link
                  key={u.username}
                  id={`sr-${i}`}
                  role="option"
                  aria-selected={i === active}
                  className="search-hit"
                  to={`/users/${encodeURIComponent(u.username)}`}
                  onClick={onClose}
                  onMouseEnter={() => setActive(i)}
                >
                  <span className="who">
                    <span className="who-name">{u.displayName}</span>
                    <span className="t-tag">@{u.username}</span>
                  </span>
                  <span className="t-small">
                    {u.linkedPlayerCount} player{u.linkedPlayerCount === 1 ? "" : "s"}
                  </span>
                </Link>
              );
            })}
          </div>
        )}
      </div>
    </dialog>
  );
}

export function SiteBar({ data }: { data: RootLoaderData | undefined }) {
  const location = useLocation();
  // A tapped tab shows as current at once, before its page has loaded.
  const going = useNavigation().location?.pathname ?? location.pathname;
  const [searching, setSearching] = useState(false);
  const items = navItems(data);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const typing = target?.closest("input, textarea, select, [contenteditable]");
      if (
        !typing &&
        ((e.key === "/" && !e.metaKey && !e.ctrlKey && !e.altKey) ||
          ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k"))
      ) {
        e.preventDefault();
        const field = document.getElementById("sr-q");
        if (window.location.pathname === "/search" && field) field.focus();
        else setSearching(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => setSearching(false), [location.pathname, location.search]);
  return (
    <>
      <header className="bar">
        <div className="bar-in wrap">
          <Link to="/" className="bar-logo" aria-label="Clash Lens home">
            <img src="/images/clashlens-wordmark.svg" alt="" width="66" height="40" />
          </Link>
          <nav className="bar-nav" aria-label="Main navigation">
            {items.map((item) => (
              <Link
                key={item.label}
                to={item.to}
                aria-current={item.match(going) ? "page" : undefined}
                prefetch="intent"
              >
                {item.label}
              </Link>
            ))}
          </nav>
          <div className="bar-tools">
            {/* The Search page's own field is the search there. */}
            {location.pathname === "/search" ? null : (
              <button
                type="button"
                className="bar-find"
                onClick={() => setSearching(true)}
                aria-label="Find a player"
              >
                <Icon name="search" size={18} />
                <span className="bar-find-text">Find a player</span>
                <kbd>/</kbd>
              </button>
            )}
            <ThemeButton />
            <AccountMenu data={data} />
          </div>
        </div>
      </header>
      <SearchDialog open={searching} onClose={() => setSearching(false)} />
    </>
  );
}

/** Phone and iPad portrait: the main pages as words along the bottom. */
export function TabBar({ data }: { data: RootLoaderData | undefined }) {
  const location = useLocation();
  const pending = useNavigation().location;
  // A tapped tab shows as current at once, before its page has loaded.
  const going = pending?.pathname ?? location.pathname;
  const items: NavItem[] = [
    { to: "/", label: "Home", match: (p) => p === "/" },
    ...navItems(data),
  ];
  return (
    <nav className="tabbar" aria-label="Main navigation">
      {items.map((item) => (
        <Link
          key={item.label}
          to={item.to}
          aria-current={item.match(going) ? "page" : undefined}
          onClick={(e) => {
            // A second tap on a tab still loading doesn't ask for the page again.
            if (pending && `${pending.pathname}${pending.search}` === item.to)
              e.preventDefault();
          }}
        >
          {item.label}
        </Link>
      ))}
    </nav>
  );
}

export function LoadingLine() {
  const navigation = useNavigation();
  return navigation.state === "loading" ? (
    <div className="loading-bar" aria-hidden="true" />
  ) : null;
}

export function UpdatesLine({ status }: { status: RootLoaderData["updateStatus"] }) {
  const now = useNow();
  if (!status || (!status.lastCollectedAt && !status.oldestWaitingSavedAt)) return null;
  const since = status.lastCollectedAt ?? status.oldestWaitingSavedAt;
  return (
    <div className="updates" role="status">
      <div className="wrap">
        <Icon name="clock" size={16} />
        <span>
          Updates are delayed. Showing saved data
          {since ? `, newest from ${ago(since, now) ?? "earlier"}` : ""}.
        </span>
      </div>
    </div>
  );
}

export function SiteFoot({ analyticsButton }: { analyticsButton: React.ReactNode }) {
  return (
    <footer className="foot">
      <div className="wrap foot-in">
        <img
          src="/images/clashlens-wordmark.svg"
          alt="Clash Lens"
          width="82"
          height="50"
          className="foot-logo"
        />
        <nav aria-label="Site information" className="foot-nav">
          <a href="/blog">Blog</a>
          <a href={DISCORD_INVITE_URL} target="_blank" rel="noreferrer">
            Discord<span className="sr"> (opens in a new tab)</span>
          </a>
          <a href="/privacy">Privacy</a>
          {analyticsButton}
        </nav>
        <p className="foot-legal t-small">
          This material is unofficial and is not endorsed by Supercell. For more
          information see Supercell's Fan Content Policy:{" "}
          <a href="https://www.supercell.com/fan-content-policy">
            www.supercell.com/fan-content-policy
          </a>
          .
        </p>
      </div>
    </footer>
  );
}
