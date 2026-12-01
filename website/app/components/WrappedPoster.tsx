import { useState } from "react";
import { Link } from "react-router";

import { canonicalPlayerPath } from "../lib/player-tag";
import { seasonDates } from "../lib/season-end";
import { posterStats, type Wrapped, type WrappedStory } from "../lib/wrapped";

const SIZE = { width: 1080, height: 1350 };
const NIGHT = "#1a1206";
const YELLOW = "#ffd447";
const ORANGE = "#ff8a1f";
const INK = "#f5eee7";
const MUTED = "#b3a79c";
const SCORE = '"Big Shoulders Display", Archivo, sans-serif';
const BODY = "Archivo, system-ui, sans-serif";

/**
 * The Season on one collectible card, with Copy link and Download image.
 * The image is drawn from the same numbers, 1080 by 1350, in the brand's
 * night colours whatever the page's theme.
 */
export function WrappedPoster({
  wrapped,
  story,
  onReplay,
}: {
  wrapped: Wrapped;
  story: WrappedStory;
  /** Starts the story again, when the poster ends one. */
  onReplay?: () => void;
}) {
  const [status, setStatus] = useState("");
  const stats = posterStats(story);
  const dates = seasonDates(story.season);
  const title = wrapped.name ?? wrapped.tag;

  async function copyLink() {
    const url = shareUrl(story.season.seasonId);
    try {
      await navigator.clipboard.writeText(url);
      setStatus("Link copied");
    } catch {
      setStatus("Copy failed. The link is in the address bar.");
    }
  }

  async function downloadImage() {
    setStatus("Drawing…");
    try {
      const blob = await drawPoster(wrapped, story, shareUrl(story.season.seasonId));
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = `clash-lens-wrapped-${wrapped.tag.slice(1)}-${story.season.seasonEnd.slice(0, 10)}.png`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
      setStatus("Image saved");
    } catch {
      setStatus("The image could not be drawn here.");
    }
  }

  return (
    <section className="wr-poster" aria-labelledby="wr-poster-title">
      <div className="wr-share">
        <button type="button" className="button button-primary" onClick={copyLink}>
          Copy link
        </button>
        <button type="button" className="button button-secondary" onClick={downloadImage}>
          Download image (PNG)
        </button>
        {onReplay ? (
          <button type="button" className="button button-secondary" onClick={onReplay}>
            Replay story
          </button>
        ) : null}
        <Link className="wr-back" to={canonicalPlayerPath(wrapped.tag)}>
          Back to the player page
        </Link>
        <span role="status" aria-live="polite" className="wr-share-status">
          {status}
        </span>
      </div>
      <div className="wr-poster-card">
        <p className="wr-poster-kicker">Season Wrapped · {dates}</p>
        <h2 id="wr-poster-title">
          <bdi>{title}</bdi>
        </h2>
        <p className="wr-poster-persona">
          <strong>{story.persona.name}</strong> {story.persona.reason}
        </p>
        <dl className="wr-poster-stats">
          {stats.map((stat) => (
            <div key={stat.label}>
              <dt>{stat.label}</dt>
              <dd>{stat.value}</dd>
            </div>
          ))}
        </dl>
        <p className="wr-poster-mark">clashlens.net</p>
      </div>
    </section>
  );
}

function shareUrl(seasonId: string): string {
  const url = new URL(window.location.href);
  url.search = new URLSearchParams({ season: seasonId }).toString();
  url.hash = "";
  return url.toString();
}

/** Lines of `text` no wider than `width` at the context's font. */
function wrapLines(context: CanvasRenderingContext2D, text: string, width: number) {
  const lines: string[] = [];
  let line = "";
  for (const word of text.split(/\s+/)) {
    const next = line ? `${line} ${word}` : word;
    if (line && context.measureText(next).width > width) {
      lines.push(line);
      line = word;
    } else line = next;
  }
  if (line) lines.push(line);
  return lines;
}

/** Shrinks the font until `text` fits `width`. */
function fit(
  context: CanvasRenderingContext2D,
  text: string,
  width: number,
  size: number,
  family: string,
) {
  let current = size;
  do {
    context.font = `800 ${current}px ${family}`;
    current -= 4;
  } while (context.measureText(text).width > width && current > 24);
}

async function drawPoster(
  wrapped: Wrapped,
  story: WrappedStory,
  url: string,
): Promise<Blob> {
  await Promise.all([
    document.fonts.load(`800 100px "Big Shoulders Display"`),
    document.fonts.load(`600 32px Archivo`),
  ]).catch(() => undefined);
  const canvas = document.createElement("canvas");
  canvas.width = SIZE.width;
  canvas.height = SIZE.height;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("no canvas");
  const pad = 80;
  const inner = SIZE.width - pad * 2;
  context.fillStyle = NIGHT;
  context.fillRect(0, 0, SIZE.width, SIZE.height);
  const band = context.createLinearGradient(0, 0, SIZE.width, 0);
  band.addColorStop(0, YELLOW);
  band.addColorStop(1, ORANGE);
  context.fillStyle = band;
  context.fillRect(0, 0, SIZE.width, 18);

  context.textBaseline = "alphabetic";
  context.fillStyle = YELLOW;
  context.font = `700 30px ${BODY}`;
  context.fillText("CLASH LENS · SEASON WRAPPED", pad, 120);
  context.fillStyle = MUTED;
  context.font = `500 30px ${BODY}`;
  context.fillText(seasonDates(story.season), pad, 166);

  context.fillStyle = INK;
  fit(context, wrapped.name ?? wrapped.tag, inner, 132, SCORE);
  context.fillText(wrapped.name ?? wrapped.tag, pad, 300);
  context.fillStyle = MUTED;
  context.font = `500 32px ${BODY}`;
  context.fillText([wrapped.tag, wrapped.clan].filter(Boolean).join(" · "), pad, 352);

  // The persona, boxed in the logo's orange.
  context.strokeStyle = ORANGE;
  context.lineWidth = 4;
  context.font = `500 32px ${BODY}`;
  const reason = wrapLines(context, story.persona.reason, inner - 64).slice(0, 3);
  const boxHeight = 120 + reason.length * 44;
  context.strokeRect(pad, 400, inner, boxHeight);
  context.fillStyle = ORANGE;
  context.font = `800 72px ${SCORE}`;
  context.fillText(story.persona.name.toUpperCase(), pad + 32, 488);
  context.fillStyle = INK;
  context.font = `500 32px ${BODY}`;
  reason.forEach((line, index) => context.fillText(line, pad + 32, 544 + index * 44));

  const stats = posterStats(story);
  const top = 400 + boxHeight + 80;
  const column = inner / 2;
  stats.forEach((stat, index) => {
    const x = pad + (index % 2) * column;
    const y = top + Math.floor(index / 2) * 170;
    context.fillStyle = MUTED;
    context.font = `600 28px ${BODY}`;
    context.fillText(stat.label.toUpperCase(), x, y);
    context.fillStyle = INK;
    fit(context, stat.value, column - 24, 96, SCORE);
    context.fillText(stat.value, x, y + 96);
  });

  context.fillStyle = MUTED;
  context.font = `500 26px ${BODY}`;
  const link = url.replace(/^https?:\/\//, "");
  context.fillText(
    wrapLines(context, link, inner)[0] ?? "clashlens.net",
    pad,
    SIZE.height - 70,
  );
  return new Promise((resolve, reject) =>
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error("empty"))),
      "image/png",
    ),
  );
}
