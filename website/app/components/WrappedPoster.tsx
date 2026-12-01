import { useEffect, useState } from "react";
import { Link } from "react-router";

import { canonicalPlayerPath } from "../lib/player-tag";
import type { Wrapped, WrappedStory } from "../lib/wrapped";
import {
  POSTER,
  drawPoster,
  posterBlob,
  posterDescription,
  posterFacts,
} from "../lib/wrapped-poster";

/**
 * The Season as one collectible image, drawn in the browser once the page
 * loads, with Copy link and Download image. The picture on the page is the
 * same file the download saves.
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
  const [image, setImage] = useState<string | null>(null);
  const facts = posterFacts(wrapped, story);
  const description = posterDescription(facts);
  const key = JSON.stringify(facts);

  useEffect(() => {
    let url: string | null = null;
    let live = true;
    drawPoster(JSON.parse(key))
      .then(posterBlob)
      .then((blob) => {
        if (!live) return;
        url = URL.createObjectURL(blob);
        setImage(url);
      })
      .catch(() => live && setStatus("The image could not be drawn here."));
    return () => {
      live = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [key]);

  async function copyLink() {
    const url = new URL(window.location.href);
    url.search = new URLSearchParams({ season: story.season.seasonId }).toString();
    url.hash = "";
    try {
      await navigator.clipboard.writeText(url.toString());
      setStatus("Link copied");
    } catch {
      setStatus("Copy failed. The link is in the address bar.");
    }
  }

  function download() {
    if (!image) return;
    const link = document.createElement("a");
    link.href = image;
    link.download = `clash-lens-wrapped-${wrapped.tag.slice(1)}-${story.season.seasonEnd.slice(0, 10)}.png`;
    link.click();
    setStatus("Image saved");
  }

  return (
    <section className="wr-poster" aria-label="Share your Season">
      <div className="wr-share">
        <button type="button" className="button button-primary" onClick={copyLink}>
          Copy link
        </button>
        <button
          type="button"
          className="button button-secondary"
          onClick={download}
          disabled={!image}
        >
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
      <figure className="wr-poster-frame">
        {image ? (
          <img
            src={image}
            alt={description}
            width={POSTER.width}
            height={POSTER.height}
          />
        ) : (
          <div className="wr-poster-wait" role="img" aria-label={description} />
        )}
      </figure>
    </section>
  );
}
