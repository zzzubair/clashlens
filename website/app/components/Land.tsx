import { useEffect, useRef } from "react";
import { useLocation } from "react-router";

import { landPitch, paintLand, type LandPlot, type LandTake } from "../lib/land";

export const LAND_TAKES: readonly LandTake[] = ["meadow", "sundown", "terraces", "trail"];

export function landTake(value: string | null | undefined): LandTake {
  return LAND_TAKES.find((take) => take === value) ?? "meadow";
}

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
      const page = document.querySelector<HTMLElement>("body > .look-a");
      land.hidden = !page;
      if (!page) return;
      const width = root.clientWidth;
      const height = document.body.offsetHeight;
      const at = (element: Element | null, edge: "top" | "bottom") =>
        element ? element.getBoundingClientRect()[edge] + window.scrollY : null;
      const take = landTake(root.dataset.take);
      const horizon =
        (take === "trail"
          ? at(page.querySelector("[data-land-crest]"), "bottom")
          : null) ??
        at(page.querySelector("[data-land='horizon']"), "bottom") ??
        0;
      const soil = at(document.querySelector(".page-footer"), "top") ?? height;
      const box = (element: Element): LandPlot => {
        const rect = element.getBoundingClientRect();
        return {
          x: rect.left + window.scrollX,
          y: rect.top + window.scrollY,
          w: rect.width,
          h: rect.height,
        };
      };
      const plots: LandPlot[] = [
        ...page.querySelectorAll("[data-plot]"),
        ...document.querySelectorAll(".page-footer > *"),
      ].flatMap((element) => {
        const kind = element.getAttribute("data-plot");
        if (kind !== "parts") return [{ ...box(element), open: kind !== "" }];
        const columns = new Map<number, LandPlot>();
        for (const part of element.querySelectorAll(":scope > *, :scope > ol > li")) {
          if (part.tagName === "OL") continue;
          const piece = box(part);
          if (!piece.w || !piece.h) continue;
          const column = columns.get(Math.round(piece.x));
          if (!column) {
            columns.set(Math.round(piece.x), { ...piece, road: true });
            continue;
          }
          const foot = Math.max(column.y + column.h, piece.y + piece.h);
          column.y = Math.min(column.y, piece.y);
          column.w = Math.max(column.w, piece.w);
          column.h = foot - column.y;
        }
        return columns.size > 1
          ? [...columns.values()]
          : [{ ...box(element), road: true }];
      });
      const sunAt = page.querySelector("[data-land-sun]")?.getBoundingClientRect();
      const sun = sunAt ? sunAt.left + sunAt.width / 2 + window.scrollX : null;
      const night = root.dataset.theme === "dark";
      const key = JSON.stringify([take, night, width, height, horizon, soil, sun, plots]);
      if (key === last) return;
      last = key;
      land.style.setProperty("--land-horizon", `${horizon}px`);
      land.style.setProperty("--land-pitch", `${landPitch(width)}px`);
      paintLand(canvas, {
        take,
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
    const main = document.querySelector("body > .look-a");
    if (main) sized.observe(main);
    const themed = new MutationObserver(queue);
    themed.observe(root, { attributeFilter: ["data-theme", "data-take"] });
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

export function TakePicker({ take }: { take: LandTake }) {
  const choose = (next: LandTake) => {
    document.cookie = `cl-take=${next}; path=/; max-age=2592000; samesite=lax`;
    document.documentElement.dataset.take = next;
    for (const button of document.querySelectorAll<HTMLElement>(".take-picker button"))
      button.setAttribute("aria-pressed", String(button.dataset.take === next));
  };
  return (
    <div className="take-picker" role="group" aria-label="Preview version">
      {LAND_TAKES.map((name) => (
        <button
          key={name}
          type="button"
          data-take={name}
          aria-pressed={name === take}
          onClick={() => choose(name)}
        >
          {name[0]?.toUpperCase()}
          {name.slice(1)}
        </button>
      ))}
    </div>
  );
}
