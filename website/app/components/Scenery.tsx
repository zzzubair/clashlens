import { useEffect, useRef, type RefObject } from "react";

import { paintScenery, type SceneryOptions } from "../lib/scenery";

export function Scenery({
  kind,
  dashboard = false,
  curb,
  shore,
  clip,
}: {
  kind: SceneryOptions["kind"];
  dashboard?: boolean;
  curb?: RefObject<HTMLCanvasElement | null>;
  shore?: RefObject<HTMLElement | null>;
  clip?: RefObject<HTMLElement | null>;
}) {
  const viewRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const canvas = (name: string) =>
      view.querySelector<HTMLCanvasElement>(`canvas.${name}`);
    const high = canvas("high");
    const skyline = canvas("skyline");
    const hills = canvas("hills");
    const near = canvas("near");
    if (!high || !skyline || !hills || !near) return;
    const top = (ref: RefObject<HTMLElement | null> | undefined) => {
      const element = ref?.current;
      return element
        ? element.getBoundingClientRect().top - view.getBoundingClientRect().top
        : undefined;
    };
    let width = -1;
    let height = -1;
    let night: boolean | null = null;
    const paint = (force = false) => {
      const dark = document.documentElement.dataset.theme === "dark";
      if (
        !force &&
        view.clientWidth === width &&
        view.clientHeight === height &&
        dark === night
      )
        return;
      width = view.clientWidth;
      height = view.clientHeight;
      night = dark;
      paintScenery(
        {
          view,
          high,
          skyline,
          hills,
          near,
          balloon: view.querySelector<HTMLElement>(".scenery-balloon"),
          curb: curb?.current ?? null,
        },
        { kind, night: dark, dashboard, shoreTop: top(shore), clipTop: top(clip) },
      );
    };
    paint(true);
    const sized = new ResizeObserver(() => paint());
    sized.observe(view);
    const themed = new MutationObserver(() => paint());
    themed.observe(document.documentElement, { attributeFilter: ["data-theme"] });
    let alive = true;
    void document.fonts?.ready.then(() => {
      if (alive) paint(true);
    });

    const still = window.matchMedia("(prefers-reduced-motion: reduce)");
    const reach = kind === "home" ? (view.clientWidth < 720 ? 84 : 203) : 34;
    let frame = 0;
    const settle = () => {
      frame = 0;
      const y = Math.min(window.scrollY, reach);
      for (const [name, speed] of [
        ["high", 0.12],
        ["skyline", 0.063],
        ["hills", 0.021],
        ["air", 0.09],
      ] as const)
        view.style.setProperty(
          `--${name}`,
          `${still.matches ? 0 : Math.floor(y * speed)}px`,
        );
    };
    const onScroll = () => {
      if (!frame) frame = requestAnimationFrame(settle);
    };
    settle();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      alive = false;
      sized.disconnect();
      themed.disconnect();
      window.removeEventListener("scroll", onScroll);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [kind, dashboard, curb, shore, clip]);

  return (
    <div className="scenery" ref={viewRef} aria-hidden="true">
      <canvas className="high" />
      <canvas className="skyline" />
      <div className="scenery-wind">
        <Balloon />
      </div>
      <canvas className="hills" />
      <canvas className="near" />
    </div>
  );
}

function Balloon() {
  return (
    <svg className="scenery-balloon" shapeRendering="crispEdges" viewBox="0 0 32 42">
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
