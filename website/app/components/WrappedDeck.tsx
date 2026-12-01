import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";

import { canonicalPlayerPath } from "../lib/player-tag";
import {
  storySlides,
  wrappedPath,
  type Wrapped,
  type WrappedStory,
} from "../lib/wrapped";
import { SLIDE_TITLES, SlideContent } from "./WrappedSlides";

// Taps on this share of the stage, from the left, go back; the rest go on.
const BACK_SHARE = 0.3;
// A swipe moves at least this far sideways, and more sideways than down.
const SWIPE_PX = 50;
const CONTROLS = "a, button, select, input, label, summary";

/**
 * The Season as a full-screen story, one slide at a time: tap the right of
 * the stage, press → or Space, or swipe left for the next slide; the left
 * of the stage, ← or a swipe right go back. The bars along the top jump
 * to any slide. `picker` is the Season choice, when there is one. Key it
 * by Season so a new Season starts at its first slide.
 */
export function WrappedDeck({
  wrapped,
  story,
  picker,
}: {
  wrapped: Wrapped;
  story: WrappedStory;
  picker: ReactNode;
}) {
  const slides = storySlides(story);
  const [index, setIndex] = useState(0);
  const last = slides.length - 1;
  const go = useCallback(
    (next: number) => setIndex(Math.max(0, Math.min(last, next))),
    [last],
  );
  const swipe = useRef<{ x: number; y: number } | null>(null);
  const swiped = useRef(false);
  const slide = slides[index]!;
  const seasonId = story.season.seasonId;

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const target = event.target as Element | null;
      if (event.key === "ArrowRight") go(index + 1);
      else if (event.key === "ArrowLeft") go(index - 1);
      // Space on a button or link presses it instead.
      else if (event.key === " " && !target?.closest(CONTROLS)) go(index + 1);
      else return;
      event.preventDefault();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [go, index]);

  return (
    <main id="main-content" tabIndex={-1} className="wr-deck" data-mood={slide}>
      <header className="wr-chrome">
        <ol className="wr-progress" aria-label="Slides">
          {slides.map((key, position) => (
            <li key={key}>
              <button
                type="button"
                className="wr-segment"
                data-state={
                  position < index ? "done" : position === index ? "current" : "todo"
                }
                aria-current={position === index ? "step" : undefined}
                aria-label={`Slide ${position + 1} of ${slides.length}: ${SLIDE_TITLES[key]}`}
                onClick={() => go(position)}
              >
                <span />
              </button>
            </li>
          ))}
        </ol>
        <div className="wr-chrome-row">
          <div className="wr-chrome-side">
            <Link className="wr-mark" to="/" aria-label="Clash Lens home">
              <img src="/images/clashlens-wordmark.svg" alt="" width="52" height="32" />
            </Link>
            {picker}
          </div>
          <div className="wr-chrome-side">
            <Link
              className="wr-chip"
              to={`${wrappedPath(wrapped.tag, seasonId)}&view=all`}
            >
              All numbers
            </Link>
            {index < last ? (
              <button type="button" className="wr-chip" onClick={() => go(last)}>
                Skip to poster
              </button>
            ) : null}
            <Link
              className="wr-chip wr-close"
              to={canonicalPlayerPath(wrapped.tag)}
              aria-label="Close Season Wrapped"
            >
              ×
            </Link>
          </div>
        </div>
      </header>

      <div
        className="wr-stage"
        aria-live="polite"
        onPointerDown={(event) => {
          swipe.current = { x: event.clientX, y: event.clientY };
          swiped.current = false;
        }}
        onPointerUp={(event) => {
          const start = swipe.current;
          swipe.current = null;
          if (!start) return;
          const dx = event.clientX - start.x;
          if (Math.abs(dx) < SWIPE_PX || Math.abs(dx) < Math.abs(event.clientY - start.y))
            return;
          swiped.current = true;
          go(dx < 0 ? index + 1 : index - 1);
        }}
        onClick={(event) => {
          if (swiped.current || (event.target as Element).closest(CONTROLS)) return;
          // Selecting words is not a tap.
          if (window.getSelection()?.toString()) return;
          const box = event.currentTarget.getBoundingClientRect();
          go(event.clientX < box.left + box.width * BACK_SHARE ? index - 1 : index + 1);
        }}
      >
        <section
          key={`${seasonId}-${slide}`}
          className="wr-slide"
          aria-roledescription="slide"
          aria-label={`${index + 1} of ${slides.length}: ${SLIDE_TITLES[slide]}`}
        >
          <SlideContent
            slide={slide}
            wrapped={wrapped}
            story={story}
            onReplay={() => go(0)}
          />
        </section>
      </div>

      <nav className="wr-controls" aria-label="Story">
        <button
          type="button"
          className="wr-nav"
          onClick={() => go(index - 1)}
          disabled={index === 0}
          aria-label="Previous slide"
        >
          ←
        </button>
        {index < last ? (
          <button
            type="button"
            className={index === 0 ? "wr-nav wr-start" : "wr-nav"}
            onClick={() => go(index + 1)}
            aria-label={index === 0 ? undefined : "Next slide"}
          >
            {index === 0 ? "Start your Wrapped →" : "→"}
          </button>
        ) : null}
      </nav>
      <noscript>
        <p className="wr-noscript">
          The story needs JavaScript.{" "}
          <a href={`${wrappedPath(wrapped.tag, seasonId)}&view=all`}>
            See all the numbers
          </a>
        </p>
      </noscript>
    </main>
  );
}
