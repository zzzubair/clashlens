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

const NOT_DRAWN = { key: "", url: "" };
const NOTHING_SAID = { key: "", words: "" };

export function WrappedPoster({
  wrapped,
  story,
  onReplay,
}: {
  wrapped: Wrapped;
  story: WrappedStory;
  onReplay?: () => void;
}) {
  const facts = posterFacts(wrapped, story);
  const description = posterDescription(facts);
  const key = JSON.stringify(facts);
  const [drawn, setDrawn] = useState(NOT_DRAWN);
  const [said, setSaid] = useState(NOTHING_SAID);
  const image = drawn.key === key ? drawn.url : null;
  const status = said.key === key ? said.words : "";
  const setStatus = (words: string) => setSaid({ key, words });

  useEffect(() => {
    let url: string | null = null;
    let live = true;
    drawPoster(JSON.parse(key))
      .then(posterBlob)
      .then((blob) => {
        if (!live) return;
        url = URL.createObjectURL(blob);
        setDrawn({ key, url });
      })
      .catch(() => live && setSaid({ key, words: "The image could not be drawn here." }));
    return () => {
      live = false;
      if (url) URL.revokeObjectURL(url);
      setDrawn(NOT_DRAWN);
      setSaid(NOTHING_SAID);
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
        <button type="button" className="lk-primary" onClick={copyLink}>
          Copy link
        </button>
        <button type="button" className="wr-chip" onClick={download} disabled={!image}>
          Download image
        </button>
        {onReplay ? (
          <button type="button" className="wr-chip" onClick={onReplay}>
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
