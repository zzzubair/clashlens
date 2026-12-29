import { playerProfileLink } from "../lib/game-links";

export function PlayerHeading({
  name,
  tag,
  clan,
  children,
}: {
  name: string;
  tag: string;
  clan: string | null;
  children?: React.ReactNode;
}) {
  return (
    <>
      <h1>
        <bdi>{name}</bdi>
      </h1>
      <p className="player-identity">
        <GameLink
          className="player-tag prominent"
          href={playerProfileLink(tag)}
          name={name}
          text={tag}
        />
        <Clan name={clan} />
        {children}
      </p>
    </>
  );
}

function Clan({ name }: { name: string | null }) {
  if (!name) return null;
  return (
    <span className="player-clan">
      <span className="player-clan-label">Clan</span>
      <bdi>{name}</bdi>
    </span>
  );
}

function GameLink({
  href,
  name,
  text = name,
  className,
}: {
  href: string;
  name: string;
  text?: string;
  className?: string;
}) {
  return (
    <a
      className={className ? `game-link ${className}` : "game-link"}
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={`Open ${name} in Clash of Clans`}
      title="Open in Clash of Clans"
    >
      <bdi>{text}</bdi>
      <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" />
      </svg>
    </a>
  );
}
