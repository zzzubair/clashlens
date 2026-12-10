import { useEffect, useState } from "react";
import { useLocation, useRevalidator } from "react-router";

import type { RankedDaySummary } from "../lib/contracts";

type LinkedDay = Pick<RankedDaySummary, "offenseEvents" | "defenseEvents">;

const CHECKS = 24;
const CHECK_EVERY_MS = 5_000;

export function LinkedBattle({
  log,
  day,
}: {
  log: RankedDaySummary[];
  day: LinkedDay | undefined;
}) {
  const location = useLocation();
  const revalidator = useRevalidator();
  // The server never sees the #battle- part, so it is read after hydration.
  const [battleId, setBattleId] = useState<string | null>(null);
  const [checksLeft, setChecksLeft] = useState(CHECKS);
  useEffect(() => setBattleId(linkedBattleId(location.hash)), [location.hash]);
  const arrival = linkedBattleArrival(battleId, day, log, checksLeft);
  const shownIn = arrival.kind === "shown" ? arrival.in : null;
  const waiting = arrival.kind === "waiting";

  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => {
      if (document.hidden || revalidator.state !== "idle") return;
      setChecksLeft((left) => left - 1);
      void revalidator.revalidate();
    }, CHECK_EVERY_MS);
    return () => clearInterval(timer);
  }, [waiting, revalidator]);

  useEffect(() => {
    if (battleId === null || shownIn === null) return;
    const id = `battle-${battleId}`;
    let frame = 0;
    let highlightTimer: ReturnType<typeof setTimeout> | undefined;
    const clear = () => document.getElementById(id)?.classList.remove("battle-arrival");
    const highlight = () => {
      if (document.hidden) return;
      cancelAnimationFrame(frame);
      clearTimeout(highlightTimer);
      clear();
      // Wait for the removed highlight to render so the two-second one restarts.
      frame = requestAnimationFrame(() => {
        frame = requestAnimationFrame(() => {
          const card = document.getElementById(id);
          if (!card?.matches(".battle-row")) return;
          const details = card.closest("details");
          if (details) details.open = true;
          card.scrollIntoView({ block: "center", behavior: "instant" });
          card.classList.add("battle-arrival");
          highlightTimer = setTimeout(clear, 2000);
        });
      });
    };
    if (document.readyState === "complete") highlight();
    else window.addEventListener("load", highlight, { once: true });
    window.addEventListener("pageshow", highlight);
    document.addEventListener("visibilitychange", highlight);
    return () => {
      cancelAnimationFrame(frame);
      clearTimeout(highlightTimer);
      window.removeEventListener("load", highlight);
      window.removeEventListener("pageshow", highlight);
      document.removeEventListener("visibilitychange", highlight);
      clear();
    };
  }, [battleId, shownIn, location.key]);

  if (arrival.kind === "none" || arrival.kind === "shown") return null;
  return (
    <aside className="notice" role="status">
      {waiting ? (
        "Still adding this battle to the Legend log. This page checks again every few seconds."
      ) : (
        <>
          This battle isn't on this page. A battle from the last few minutes can take a
          little longer.{" "}
          <button
            type="button"
            className="button secondary"
            onClick={() => {
              setChecksLeft(CHECKS);
              void revalidator.revalidate();
            }}
          >
            Check again
          </button>
        </>
      )}
    </aside>
  );
}

export type LinkedBattleArrival =
  | { kind: "none" }
  | { kind: "shown"; in: "day" | "log" }
  | { kind: "waiting" }
  | { kind: "givenUp" };

export function linkedBattleArrival(
  battleId: string | null,
  day: LinkedDay | undefined,
  log: RankedDaySummary[],
  checksLeft: number,
): LinkedBattleArrival {
  if (battleId === null) return { kind: "none" };
  const holds = (saved: LinkedDay) =>
    [...saved.offenseEvents, ...saved.defenseEvents].some(
      (event) => event.battleId === battleId,
    );
  if (day && holds(day)) return { kind: "shown", in: "day" };
  if (log.some(holds)) return { kind: "shown", in: "log" };
  return checksLeft > 0 ? { kind: "waiting" } : { kind: "givenUp" };
}

export function linkedBattleId(hash: string): string | null {
  if (!hash.startsWith("#battle-")) return null;
  try {
    return decodeURIComponent(hash.slice("#battle-".length));
  } catch {
    return null;
  }
}
