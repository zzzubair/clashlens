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
import { SLIDE_TITLES, SlideContent } from "./WrappedSlides";

// Taps on this share of the stage, from the left, go back; the rest go on.
const BACK_SHARE = 0.3;
// A swipe moves at least this far sideways, and more sideways than down.
const SWIPE_PX = 50;
const CONTROLS = "a, button, select, input, label, summary";
// Seconds each slide plays before the next, longer where there is a chart
// to read. The last slide, the poster, waits for the Clasher.
const SECONDS: Partial<Record<SlideKey, number>> = {
  opening: 5.5,
  arc: 7,
  finish: 7,
  offense: 6.5,
  defense: 6.5,
  army: 6.5,
  clock: 7,
};
// Pressing this long on the stage holds the slide instead of tapping on.
const HOLD_MS = 250;
// Official Clash of Clans Home Village theme from Supercell's Fan Kit.
const MUSIC_SRC = "/audio/wrapped-theme.mp3";
const MUSIC_VOLUME = 0.35;

function subscribeMotion(change: () => void) {
  const query = window.matchMedia("(prefers-reduced-motion: reduce)");
  query.addEventListener("change", change);
  return () => query.removeEventListener("change", change);
}

function subscribeVisibility(change: () => void) {
  document.addEventListener("visibilitychange", change);
  return () => document.removeEventListener("visibilitychange", change);
}

/**
 * The Season as a full-screen story, one slide at a time. Each slide plays
 * for a few seconds while its bar along the top fills, then the next one
 * follows, until the poster. Pause, or press and hold the stage, to stop
 * the clock; reduced motion turns playing off. Tap the right of the stage,
 * press → or Space, or swipe left for the next slide; the left of the
 * stage, ← or a swipe right go back; the bars jump to any slide. `picker`
 * is the Season choice, when there is one. Key it by Season so a new
 * Season starts at its first slide.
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
  const holding = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [playing, setPlaying] = useState(true);
  const [held, setHeld] = useState(false);
  const [soundOn, setSoundOn] = useState(true);
  const audioRef = useRef<HTMLAudioElement | null>(null);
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

  // Music starts on by default; browsers that block autoplay with sound
  // unlock it on the first tap or key press unless the Clasher muted it.
  useEffect(() => {
    const audio = audioRef.current;
    if (!audio) return;
    audio.volume = MUSIC_VOLUME;
    if (!soundOn || hidden) {
      audio.pause();
      return;
    }
    let active = true;
    const unlock = (event: Event) => {
      if (!active) return;
      const target = event.target as Element | null;
      if (target?.closest("[data-sound-toggle]")) return;
      void audio.play().catch(() => {});
      stopListening();
    };
    const stopListening = () => {
      window.removeEventListener("pointerdown", unlock, true);
      window.removeEventListener("keydown", unlock, true);
    };
    const attempt = audio.play();
    if (attempt && typeof attempt.catch === "function") {
      attempt.catch(() => {
        if (!active) return;
        window.addEventListener("pointerdown", unlock, true);
        window.addEventListener("keydown", unlock, true);
      });
    }
    return () => {
      active = false;
      stopListening();
    };
  }, [soundOn, hidden]);

  useEffect(() => {
    const audio = audioRef.current;
    return () => {
      audio?.pause();
    };
  }, []);

  function release() {
    if (holding.current) clearTimeout(holding.current);
    holding.current = null;
  }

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
            <audio ref={audioRef} src={MUSIC_SRC} loop preload="auto" />
            <button
              type="button"
              className="wr-chip wr-play"
              data-sound-toggle="true"
              aria-label={soundOn ? "Mute music" : "Play music"}
              aria-pressed={soundOn}
              onClick={() => setSoundOn((on) => !on)}
            >
              <svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">
                {soundOn ? (
                  <path d="M2 5.5h3l4-3.5v12L5 10.5H2v-5zm9.2-.7a4.5 4.5 0 0 1 0 6.4l-.9-.9a3.2 3.2 0 0 0 0-4.6l.9-.9zm2-2a7.3 7.3 0 0 1 0 10.4l-.9-.9a6 6 0 0 0 0-8.6l.9-.9z" />
                ) : (
                  <path d="M2 5.5h3l4-3.5v12L5 10.5H2v-5zm9.1.4L12.5 7.3l1.4-1.4.9.9-1.4 1.4 1.4 1.4-.9.9-1.4-1.4-1.4 1.4-.9-.9 1.4-1.4-1.4-1.4.9-.9z" />
                )}
              </svg>
            </button>
            {seconds !== undefined ? (
              <button
                type="button"
                className="wr-chip wr-play"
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
          release();
          holding.current = setTimeout(() => setHeld(true), HOLD_MS);
        }}
        onPointerCancel={() => {
          release();
          setHeld(false);
        }}
        onPointerUp={(event) => {
          release();
          const start = swipe.current;
          swipe.current = null;
          // Letting go of a hold plays on from where the slide stopped.
          if (held) {
            setHeld(false);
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
