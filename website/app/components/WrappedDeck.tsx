import {
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { Link } from "react-router";

import { canonicalPlayerPath } from "../lib/player-tag";
import {
  storySlides,
  wrappedPath,
  type SlideKey,
  type Wrapped,
  type WrappedStory,
} from "../lib/wrapped";
import { WrappedScene } from "./WrappedScene";
import { SLIDE_TITLES, SlideContent } from "./WrappedSlides";

const BACK_SHARE = 0.3;
const SWIPE_PX = 50;
const CONTROLS = "a, button, select, input, label, summary";
const SECONDS: Partial<Record<SlideKey, number>> = {
  opening: 5.5,
  arc: 7,
  finish: 7,
  offense: 6.5,
  defense: 6.5,
  army: 6.5,
  clock: 7,
};
const OWN_KEYS = "select, input";
const HOLD_MS = 250;

function subscribeMotion(change: () => void) {
  const query = window.matchMedia("(prefers-reduced-motion: reduce)");
  query.addEventListener("change", change);
  return () => query.removeEventListener("change", change);
}

function subscribeVisibility(change: () => void) {
  document.addEventListener("visibilitychange", change);
  return () => document.removeEventListener("visibilitychange", change);
}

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
  const holding = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [playing, setPlaying] = useState(true);
  const [held, setHeld] = useState(false);
  const still = useSyncExternalStore(
    subscribeMotion,
    () => window.matchMedia("(prefers-reduced-motion: reduce)").matches,
    () => false,
  );
  const hidden = useSyncExternalStore(
    subscribeVisibility,
    () => document.hidden,
    () => false,
  );
  const slide = slides[index]!;
  const seasonId = story.season.seasonId;
  const seconds = still ? undefined : SECONDS[slide];
  const running = seconds !== undefined && playing && !held && !hidden;

  function release() {
    if (holding.current) clearTimeout(holding.current);
    holding.current = null;
  }

  useEffect(() => {
    function letGo() {
      release();
      swipe.current = null;
      setHeld(false);
    }
    const ends = ["pointerup", "pointercancel", "blur"];
    for (const end of ends) window.addEventListener(end, letGo);
    return () => {
      release();
      for (const end of ends) window.removeEventListener(end, letGo);
    };
  }, []);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const target = event.target instanceof Element ? event.target : null;
      if (target?.closest(OWN_KEYS)) return;
      if (event.key === "ArrowRight") go(index + 1);
      else if (event.key === "ArrowLeft") go(index - 1);
      else if (event.key === " " && !target?.closest(CONTROLS)) go(index + 1);
      else return;
      event.preventDefault();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [go, index]);

  return (
    <main
      id="main-content"
      tabIndex={-1}
      className="wr-deck look-a"
      data-land="own"
      data-slide={slide}
    >
      <WrappedScene progress={last === 0 ? 1 : index / last} still={still} />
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
                <span>
                  {position === index && seconds !== undefined ? (
                    <i
                      key={`${seasonId}-${index}`}
                      className="wr-fill"
                      style={{
                        animationDuration: `${seconds}s`,
                        animationPlayState: running ? "running" : "paused",
                      }}
                      onAnimationEnd={() => go(index + 1)}
                    />
                  ) : null}
                </span>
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
            {seconds !== undefined ? (
              <button
                type="button"
                className="wr-chip wr-square"
                aria-label={playing ? "Pause story" : "Play story"}
                onClick={() => setPlaying(!playing)}
              >
                <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                  {playing ? (
                    <path d="M3 2h3.5v12H3zM9.5 2H13v12H9.5z" />
                  ) : (
                    <path d="M4 2l10 6-10 6z" />
                  )}
                </svg>
              </button>
            ) : null}
            <Link
              className="wr-chip wr-square"
              to={canonicalPlayerPath(wrapped.tag)}
              aria-label="Close Season Wrapped"
            >
              <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                <path d="M2 4l2-2 4 4 4-4 2 2-4 4 4 4-2 2-4-4-4 4-2-2 4-4z" />
              </svg>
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
          release();
          holding.current = setTimeout(() => setHeld(true), HOLD_MS);
        }}
        onPointerUp={(event) => {
          release();
          const start = swipe.current;
          swipe.current = null;
          if (held) {
            swiped.current = true;
            return;
          }
          if (!start) return;
          const dx = event.clientX - start.x;
          if (Math.abs(dx) < SWIPE_PX || Math.abs(dx) < Math.abs(event.clientY - start.y))
            return;
          swiped.current = true;
          go(dx < 0 ? index + 1 : index - 1);
        }}
        onClick={(event) => {
          if (swiped.current || (event.target as Element).closest(CONTROLS)) return;
          if (window.getSelection()?.toString()) return;
          const box = event.currentTarget.getBoundingClientRect();
          go(event.clientX < box.left + box.width * BACK_SHARE ? index - 1 : index + 1);
        }}
      >
        <section
          key={`${seasonId}-${slide}`}
          className="wr-slide lk-sign lk-posts"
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
        {index > 0 ? (
          <button
            type="button"
            className="wr-chip wr-square"
            onClick={() => go(index - 1)}
            aria-label="Previous slide"
          >
            <Arrow back />
          </button>
        ) : null}
        <Link className="wr-chip" to={`${wrappedPath(wrapped.tag, seasonId)}&view=all`}>
          All numbers
        </Link>
        {index < last ? (
          <>
            <button
              type="button"
              className="wr-chip"
              onClick={() => go(last)}
              aria-label="Skip to poster"
            >
              Skip
            </button>
            {index === 0 ? (
              <button type="button" className="wr-start lk-primary" onClick={() => go(1)}>
                Start
              </button>
            ) : (
              <button
                type="button"
                className="wr-chip wr-square"
                onClick={() => go(index + 1)}
                aria-label="Next slide"
              >
                <Arrow />
              </button>
            )}
          </>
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

function Arrow({ back = false }: { back?: boolean }) {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      <path d={back ? "M8 2v4h7v4H8v4L1 8z" : "M8 2v4H1v4h7v4l7-6z"} />
    </svg>
  );
}
