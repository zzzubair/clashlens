import { useEffect, useRef } from "react";

import { landPitch, paintLand } from "../lib/land";

const COLUMN_PX = 640;
const SINK_MS = 900;
const SINK_STEPS = 9;

export function WrappedScene({ progress, still }: { progress: number; still: boolean }) {
  const view = useRef<HTMLCanvasElement>(null);
  const shown = useRef(progress);
  useEffect(() => {
    const canvas = view.current;
    if (!canvas) return;
    const root = document.documentElement;
    const paint = () => {
      const { clientWidth: width, clientHeight: height } = canvas;
      if (!width || !height) return;
      const phone = width < 720;
      const horizon = Math.round(height * (phone ? 0.6 : 0.66));
      canvas.style.setProperty("--land-pitch", `${landPitch(width)}px`);
      paintLand(canvas, {
        night: root.dataset.theme === "dark",
        width,
        height,
        horizon,
        soil: height,
        sun: phone ? width / 2 : null,
        sunLift: (1 - shown.current) * horizon * 0.55,
        plots: phone
          ? []
          : [{ x: (width - COLUMN_PX) / 2, y: 0, w: COLUMN_PX, h: height, open: true }],
      });
    };
    let timer: ReturnType<typeof setInterval> | undefined;
    const from = shown.current;
    if (still || from === progress) {
      shown.current = progress;
      paint();
    } else {
      let step = 0;
      timer = setInterval(() => {
        step += 1;
        const share = step / SINK_STEPS;
        shown.current =
          step >= SINK_STEPS ? progress : from + (progress - from) * share * (2 - share);
        paint();
        if (step >= SINK_STEPS) clearInterval(timer);
      }, SINK_MS / SINK_STEPS);
    }
    const sized = new ResizeObserver(paint);
    sized.observe(canvas);
    const themed = new MutationObserver(paint);
    themed.observe(root, { attributeFilter: ["data-theme"] });
    return () => {
      clearInterval(timer);
      sized.disconnect();
      themed.disconnect();
    };
  }, [progress, still]);
  return <canvas ref={view} className="wr-scene" aria-hidden="true" />;
}
