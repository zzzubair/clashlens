import {
  useEffect,
  useState,
  useSyncExternalStore,
  type ComponentProps,
  type ReactNode,
} from "react";
import { Link } from "react-router";
import { Icon, type IconName } from "./icons";

const NUM = new Intl.NumberFormat("en-GB");

export function num(value: number | null | undefined, empty = "–"): string {
  return value === null || value === undefined || Number.isNaN(value)
    ? empty
    : NUM.format(value);
}

export function signed(value: number | null | undefined, empty = "–"): string {
  if (value === null || value === undefined || Number.isNaN(value)) return empty;
  if (value === 0) return "0";
  return `${value > 0 ? "+" : "−"}${NUM.format(Math.abs(value))}`;
}

/** A signed trophy change, green up and red down. */
export function Delta({
  value,
  className = "",
  empty = "–",
}: {
  value: number | null | undefined;
  className?: string;
  empty?: string;
}) {
  const tone =
    value === null || value === undefined
      ? "zero"
      : value > 0
        ? "pos"
        : value < 0
          ? "neg"
          : "zero";
  return <span className={`delta ${tone} ${className}`}>{signed(value, empty)}</span>;
}

export function Stars({ count, of = 3 }: { count: number; of?: number }) {
  return (
    <span
      className="stars"
      role="img"
      aria-label={`${count} star${count === 1 ? "" : "s"}`}
    >
      {Array.from({ length: of }, (_, i) => (
        <i key={i} className={i < count ? "on" : ""} />
      ))}
    </span>
  );
}

export function playerPath(tag: string, search = ""): string {
  return `/players/${encodeURIComponent(tag)}${search}`;
}

/** Name over tag; the name links to the player page. */
export function Who({
  name,
  tag,
  sub,
  link = true,
  state,
}: {
  name: string | null;
  tag: string;
  sub?: ReactNode;
  link?: boolean;
  state?: unknown;
}) {
  const label = name && name.trim() ? name : tag;
  return (
    <span className="who">
      {link ? (
        <Link className="who-name" to={playerPath(tag)} state={state} prefetch="intent">
          {label}
        </Link>
      ) : (
        <span className="who-name">{label}</span>
      )}
      <span className="t-tag ellipsis">
        {tag}
        {sub ? <> · {sub}</> : null}
      </span>
    </span>
  );
}

/** An icon-only button: the label is its accessible name and its tooltip. */
export function IconButton({
  icon,
  label,
  tipSide,
  ...rest
}: {
  icon: IconName;
  label: string;
  tipSide?: "left" | "up";
} & ComponentProps<"button">) {
  return (
    <button
      type="button"
      className="icon-btn"
      aria-label={label}
      data-tip={label}
      data-tip-side={tipSide}
      {...rest}
    >
      <Icon name={icon} />
    </button>
  );
}

export function IconLink({
  icon,
  label,
  to,
  tipSide,
  ...rest
}: { icon: IconName; label: string; to: string; tipSide?: "left" | "up" } & Omit<
  ComponentProps<typeof Link>,
  "to"
>) {
  return (
    <Link
      className="icon-btn"
      to={to}
      aria-label={label}
      data-tip={label}
      data-tip-side={tipSide}
      {...rest}
    >
      <Icon name={icon} />
    </Link>
  );
}

/** The browser's clock, ticking every `everyMs`; null during server render
 *  so the first paint never disagrees with the server. */
export function useNow(everyMs = 30_000): number | null {
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(timer);
  }, [everyMs]);
  return now;
}

export function ago(iso: string | null | undefined, now: number | null): string | null {
  if (!iso || now === null) return null;
  const s = Math.max(0, (now - Date.parse(iso)) / 1000);
  if (s < 60) return "just now";
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h} h ago`;
  return `${Math.floor(h / 24)} days ago`;
}

const TIME = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const TIME_UTC = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit",
  minute: "2-digit",
  timeZone: "UTC",
});
const noSubscribe = () => () => {};
const DAY = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  timeZone: "UTC",
});

/**
 * "14:05" in the reader's own time zone. The server doesn't know that zone,
 * so the page arrives with the UTC time and switches once its scripts start;
 * otherwise the two disagree and React throws the server's page away.
 */
export function Clock({
  iso,
  className,
}: {
  iso: string | null | undefined;
  className?: string;
}) {
  const local = useSyncExternalStore(
    noSubscribe,
    () => true,
    () => false,
  );
  // An empty cell still holds its place in a battle row.
  if (!iso) return <span className={className} />;
  return (
    <time className={className} dateTime={iso}>
      {(local ? TIME : TIME_UTC).format(new Date(iso))}
    </time>
  );
}

/** "30 Nov": a Legend day by the UTC date of its starting Reset. */
export function dayDate(iso: string | null | undefined): string {
  return iso ? DAY.format(new Date(iso)) : "";
}

/** A titled region with its heading on the left rail on wide screens. */
export function Section({
  title,
  id,
  aside,
  children,
  className = "",
}: {
  title: ReactNode;
  id?: string;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section
      className={`band ${className}`}
      id={id}
      aria-labelledby={id ? `${id}-h` : undefined}
    >
      <div className="band-head">
        <h2 className="t-title" id={id ? `${id}-h` : undefined}>
          {title}
        </h2>
        {aside ? <div className="band-aside">{aside}</div> : null}
      </div>
      <div className="band-body">{children}</div>
    </section>
  );
}

export function Notice({
  tone,
  children,
}: {
  tone?: "bad" | "good";
  children: ReactNode;
}) {
  return (
    <p className={`notice ${tone ?? ""}`} role={tone === "bad" ? "alert" : "status"}>
      <Icon name={tone === "good" ? "check" : "info"} size={18} />
      <span>{children}</span>
    </p>
  );
}

/** A size step for a big player name, so long game names shrink instead of breaking mid-word. */
export function nameFit(name: string): string {
  const n = [...name].length;
  return n > 14 ? "fit-s" : n > 9 ? "fit-m" : "";
}
