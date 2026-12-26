import { useEffect, useRef } from "react";
import { useLocation } from "react-router";

import { landPitch, paintLand, type LandPlot } from "../lib/land";

const TITLES_THAT_END_THE_SKY = [
  ".page-hero, .hero, .page-head, .compare-title-row, .player-identity",
  "h1",
];
const SIGNS =
  ".standings-board, .season-summary, .legend-log, .past-seasons, .analytics-results, .compare-board, .gain-lines, .group-card, .form-panel, .empty-state, .settings-group, .crew-board, .crew-panel, .search-results, .wr-card, .wrapped-link, .notice, [aria-label='Player lookup']";
const PARTS = `:scope > *, ${SIGNS}`;
const firstVisible = (page: HTMLElement, title: string) =>
  [...page.querySelectorAll(title)].find((words) => words.getClientRects().length > 0) ??
  null;
const CLEAR_ROUND_WORDS_PX = 14;

export function Land() {
  const view = useRef<HTMLDivElement>(null);
  const { pathname } = useLocation();
  useEffect(() => {
    const land = view.current;
    const canvas = land?.querySelector("canvas");
    if (!land || !canvas) return;
    const root = document.documentElement;
    let last = "";
    let frame = 0;
    const paint = () => {
      frame = 0;
      const page = document.querySelector<HTMLElement>(
        "body > main:not([data-land='own'])",
      );
      land.hidden = !page;
      if (!page) return;
      const width = root.clientWidth;
      const height = document.body.offsetHeight;
      const at = (element: Element | null, edge: "top" | "bottom") =>
        element ? element.getBoundingClientRect()[edge] + window.scrollY : null;
      const horizon =
        at(page.querySelector("[data-land='horizon']"), "bottom") ??
        TITLES_THAT_END_THE_SKY.map((title) =>
          at(firstVisible(page, title), "bottom"),
        ).find((foot) => foot !== null) ??
        0;
      const soil = at(document.querySelector(".page-footer"), "top") ?? height;
      const box = (element: Element | Range): LandPlot => {
        const rect = element.getBoundingClientRect();
        return {
          x: rect.left + window.scrollX,
          y: rect.top + window.scrollY,
          w: rect.width,
          h: rect.height,
        };
      };
      const wordsOnly = (element: Element): LandPlot => {
        const range = document.createRange();
        range.selectNodeContents(element);
        const { x, y, w, h } = box(range);
        return {
          x: x - CLEAR_ROUND_WORDS_PX,
          y: y - CLEAR_ROUND_WORDS_PX,
          w: w + 2 * CLEAR_ROUND_WORDS_PX,
          h: h + 2 * CLEAR_ROUND_WORDS_PX,
          open: true,
        };
      };
      const marked = [...page.querySelectorAll("[data-plot]")];
      const unmarked = marked.length ? [] : [...page.querySelectorAll(PARTS)];
      const plots: LandPlot[] = [
        ...marked.map((element) => ({
          ...box(element),
          open: element.getAttribute("data-plot") === "open",
        })),
        ...unmarked.flatMap((element) => {
          if (!element.matches(TITLES_THAT_END_THE_SKY.join()))
            return [{ ...box(element), open: !element.matches(SIGNS) }];
          return element.matches("h1, .player-identity")
            ? [wordsOnly(element)]
            : [...element.children].map(wordsOnly);
        }),
        ...[...document.querySelectorAll(".page-footer > *")].map(box),
      ];
      const sunAt = page.querySelector("[data-land-sun]")?.getBoundingClientRect();
      const sun = sunAt ? sunAt.left + sunAt.width / 2 + window.scrollX : null;
      const night = root.dataset.theme === "dark";
      const key = JSON.stringify([night, width, height, horizon, soil, sun, plots]);
      if (key === last) return;
      last = key;
      land.style.setProperty("--land-horizon", `${horizon}px`);
      land.style.setProperty("--land-pitch", `${landPitch(width)}px`);
      paintLand(canvas, {
        night,
        width,
        height,
        horizon,
        soil: soil - 14,
        sun,
        plots,
      });
    };
    const queue = () => {
      if (!frame) frame = requestAnimationFrame(paint);
    };
    paint();
    const sized = new ResizeObserver(queue);
    sized.observe(document.body);
    const main = document.querySelector("body > main");
    if (main) sized.observe(main);
    const themed = new MutationObserver(queue);
    themed.observe(root, { attributeFilter: ["data-theme"] });
    const moved = new MutationObserver(queue);
    if (main) moved.observe(main, { childList: true, subtree: true });
    void document.fonts?.ready.then(queue);
    return () => {
      sized.disconnect();
      themed.disconnect();
      moved.disconnect();
      if (frame) cancelAnimationFrame(frame);
    };
  }, [pathname]);

  return (
    <div className="land" ref={view} aria-hidden="true" hidden>
      <canvas />
      <div className="land-air">
        <Cloud className="land-cloud land-cloud-1" />
        <Cloud className="land-cloud land-cloud-2" />
        <Balloon />
      </div>
    </div>
  );
}

function Cloud({ className }: { className: string }) {
  return (
    <svg className={className} shapeRendering="crispEdges" viewBox="0 0 48 18">
      <path
        fill="var(--land-cloud-top)"
        d="M16 0h10v2h4v2h6v2h4v4h4v2h4v4H0v-4h4V8h4V4h4V2h4Z"
      />
      <path fill="var(--land-cloud-mid)" d="M6 10h8V8h12v2h10v2h8v2h4v2H0v-4h6Z" />
      <path fill="var(--land-cloud-base)" d="M0 16h48v2H0Z" />
    </svg>
  );
}

function Balloon() {
  return (
    <svg className="land-balloon" shapeRendering="crispEdges" viewBox="0 0 32 42">
      <path
        fill="#4a2940"
        d="M10 0h12v2h4v2h2v3h2v3h2v12h-2v3h-3v3h-3v3h-3v5h-1v5h-8v-5h-1v-5H8v-3H5v-3H2v-3H0V10h2V7h2V4h2V2h4Z"
      />
      <path
        fill="#e85430"
        d="M10 2h12v2h4v3h2v4h2v10h-2v3h-3v2h-3v3H10v-3H7v-2H4v-3H2V11h2V7h2V4h4Z"
      />
      <path
        fill="#a73638"
        d="M22 4h2v4h2v5h2v7h-2v3h-2v3h-2v3H10v-3h5v-2h5v-2h2V18h2v-7h-2Z"
      />
      <path
        fill="#ffd55d"
        d="M13 2h5v2h2v5h1v7h-1v6h-2v5h-5v-5h-2v-6h-1V9h1V4h2ZM2 16h28v2H2Z"
      />
      <path fill="#fff3b8" d="M7 6h3v3H7v4H4V9h3Zm7-2h3v5h-3Z" />
      <path fill="#f29c35" d="M13 31h6v4h-6Zm0 6h6v2h-6Z" />
    </svg>
  );
}
