// The player page's state: Refresh, the tracking lookup and the Season
// clock. Moved unchanged from the old page so its behaviour stays the same.
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { useFetcher, useRevalidator, useSearchParams } from "react-router";
import type { RefreshError, RefreshWork } from "../lib/contracts";
import { validDay } from "../lib/legend-log-data";
import { usePlayerLookupEvent } from "../components/Analytics";
import { useServerTime } from "../components/Provenance";
import { useSeasonReread } from "../components/SeasonReread";
import {
  dayEnd,
  explainsNoResults,
  legendDayKey,
  newestPlayer,
  playerLookupView,
  savedDays,
  selectPlayerHistory,
} from "../lib/player-lookup-text";
import {
  REFRESH_IDLE,
  automaticRefreshFor,
  followUpRead,
  pollStatus,
  lookupWaitTick,
  playerRefreshStep,
  pollAnswer,
  pollThrew,
  reloadedHere,
  refreshSettled as settledRefresh,
  shownRefreshStatus,
  type AutomaticRefresh,
  type LookupWait,
} from "../lib/player-refresh";
import { inGap, logGaps, gapLabel } from "../lib/season-shape";
import type { PlayerLoaderData } from "./data/player.server";

let documentReload: "unread" | "read" = "unread";

export function usePlayerModel(data: PlayerLoaderData) {
  const [searchParams] = useSearchParams();
  const selectedDay = validDay(searchParams.get("day"));
  const refreshFetcher = useFetcher<RefreshWork | RefreshError | null>();
  const revalidator = useRevalidator();
  const [refresh, dispatchRefresh] = useReducer(playerRefreshStep, REFRESH_IDLE);
  const [lookupWait, setLookupWait] = useState<LookupWait>("waiting");
  const lookupStartedAt = useRef(Date.now());
  const automaticRefresh = useRef<AutomaticRefresh>("undecided");
  useEffect(() => {
    const status = data.refreshStatus;
    if (status && status.tag === data.requestedTag) {
      dispatchRefresh({ type: "loaderStatus", now: Date.now(), status });
    }
  }, [data.refreshStatus]);

  useEffect(() => {
    dispatchRefresh({
      type: "answered",
      now: Date.now(),
      answer: refreshFetcher.data,
      tag: data.requestedTag,
    });
  }, [refreshFetcher.data]);

  const { submit: submitRefreshForm, reset: resetRefresh } = refreshFetcher;
  const startRefresh = useCallback(
    (form: Record<string, string>, action: string) => {
      dispatchRefresh({ type: "submit", now: Date.now() });
      submitRefreshForm(form, { method: "post", action });
    },
    [submitRefreshForm],
  );

  const refreshFailure = refresh.phase === "stopped" ? refresh.failure : null;
  const refreshSettled = settledRefresh(refresh, refreshFetcher.state === "idle");
  const deadline = refresh.phase === "idle" ? null : refresh.deadline;
  const visibleStatus = shownRefreshStatus(
    refresh,
    data.refreshStatus?.tag === data.requestedTag ? data.refreshStatus : null,
  );
  const player = newestPlayer(visibleStatus, data);
  const explained = explainsNoResults(data.lookup);
  const [explainedVisit, setExplainedVisit] = useState(explained);
  if (explained && !explainedVisit) setExplainedVisit(true);
  const { trackedPlayer, lookup, minuteChecks, isChecking } = playerLookupView(
    player,
    data.lookup,
    explainedVisit,
  );
  usePlayerLookupEvent(data.requestedTag, trackedPlayer, lookup);
  const loadedAt = player?.calendar.as_of;
  const now = useServerTime(loadedAt);
  // Python worked the page's facts out for one Legend day, so the page reads
  // them again at its end, as its clock moved them on before; once the
  // trusted clock passes Season Reset they are withheld until that read lands.
  const seasonExpired = useSeasonReread(
    loadedAt,
    minuteChecks || !!trackedPlayer?.profile.seasonResetPending,
    data.selectedSeason === null,
    !!data.lookup && !["checking", "tracking"].includes(data.lookup.state),
    player?.calendar.day_end,
    player?.calendar.season_end,
  );
  const allHistory = seasonExpired ? [] : selectPlayerHistory(player);
  // A partial Season's log: one row for each stretch with no Legend I
  // battles, in place of its days.
  const shape = seasonExpired ? null : (player?.seasonShape ?? null);
  const shapeGaps = shape?.partial ? logGaps(shape) : [];
  const history =
    shape && shapeGaps.length > 0
      ? allHistory.filter(({ day }) => !inGap(shapeGaps, shape, day))
      : allHistory;
  const gaps = shape
    ? shapeGaps.map((gap) => ({
        start: gap.lastStart,
        label: gapLabel(shape, gap),
        kind: gap.kind,
      }))
    : [];
  // A player now outside Legend I shows the total they left on.
  const leftOn =
    player && shape?.outsideNow && shape.lastLegendDay
      ? dayEnd(shape.lastLegendDay).trophies
      : null;
  const droppedRun = shape
    ? [...shape.runs].reverse().find((run) => run.dropped)
    : undefined;
  const todayEnded =
    player?.currentDay != null && Date.parse(player.currentDay.end ?? "") <= now;
  const today = todayEnded ? null : (player?.currentDay ?? null);
  // Today's day starts folded; an ended day with a real problem starts open.
  const openDay =
    selectedDay ??
    (player?.currentDay && todayEnded && !player.currentDay.presentation!.live_routine
      ? legendDayKey(player.currentDay.start)
      : null);
  // A linked day outside the current Season's log, such as an ended Season's,
  // shows its battles from the days the page already has.
  const pastDayKey =
    data.selectedSeason !== null ||
    !history.some(({ day }) => legendDayKey(day.start) === selectedDay)
      ? selectedDay
      : null;
  const pastDay = player
    ? savedDays(player).find((day) => legendDayKey(day.start) === pastDayKey)
    : undefined;
  useEffect(() => {
    if (!isChecking || lookupWait === "exhausted") return;
    const timer = setInterval(() => {
      const tick = lookupWaitTick(
        lookupStartedAt.current,
        Date.now(),
        revalidator.state !== "idle",
      );
      if (tick === "exhaust") setLookupWait("exhausted");
      else if (tick === "read") revalidator.revalidate();
    }, 1000);
    return () => clearInterval(timer);
  }, [isChecking, lookupWait, revalidator]);
  const { revalidate } = revalidator;
  const refreshResourcePath = player
    ? `/resources/players/${encodeURIComponent(player.tag)}/refresh`
    : null;

  useEffect(() => {
    if (automaticRefresh.current === "decided") return;
    const navigation = performance.getEntriesByType?.("navigation")[0] as
      PerformanceNavigationTiming | undefined;
    const isDocumentReload =
      documentReload === "unread" && reloadedHere(navigation, window.location.pathname);
    documentReload = "read";
    if (trackedPlayer === null) return;
    // Decide once per visit, including when saved data is already recent.
    // Fetcher updates and revalidation must not spend another Refresh allowance.
    automaticRefresh.current = "decided";
    const send = automaticRefreshFor(
      trackedPlayer.profile.freshness.ageSeconds,
      isDocumentReload,
    );
    if (send === null) return;
    startRefresh(
      send.trigger === "reload"
        ? { idempotencyKey: data.noJsIdempotencyKey }
        : { idempotencyKey: data.noJsIdempotencyKey, trigger: "automatic" },
      `/resources/players/${encodeURIComponent(trackedPlayer.tag)}/refresh`,
    );
  }, [trackedPlayer, data.noJsIdempotencyKey, startRefresh]);

  useEffect(() => {
    if (deadline === null || refreshSettled) return;
    const timer = setTimeout(() => {
      resetRefresh();
      dispatchRefresh({ type: "timedOut" });
    }, deadline - Date.now());
    return () => clearTimeout(timer);
  }, [deadline, refreshSettled, resetRefresh]);

  const workId = refresh.phase === "polling" ? refresh.status.workId : null;
  useEffect(() => {
    if (!workId || refreshResourcePath === null || deadline === null) return;
    let cancelled = false;
    const late = () => cancelled || Date.now() >= deadline;
    const stop = pollStatus(async (signal) => {
      try {
        const response = await fetch(
          `${refreshResourcePath}?workId=${encodeURIComponent(workId)}`,
          { cache: "no-store", headers: { Accept: "application/json" }, signal },
        );
        const payload: unknown = await response.json();
        if (late()) return;
        dispatchRefresh(pollAnswer(response.ok, payload, workId, player?.tag));
      } catch (error) {
        if (signal.aborted || late()) return;
        const failed = pollThrew(error);
        if (failed) dispatchRefresh(failed);
      }
    }, late);
    return () => {
      cancelled = true;
      stop();
    };
  }, [deadline, player?.tag, refreshResourcePath, workId]);

  const revalidatorState = useRef(revalidator.state);
  revalidatorState.current = revalidator.state;
  const completedWorkId =
    refresh.phase !== "idle" && visibleStatus?.state === "complete"
      ? visibleStatus.workId
      : null;
  const followUp = useMemo(() => followUpRead(() => void revalidate()), [revalidate]);
  useEffect(() => {
    if (completedWorkId === null) return;
    const timers = [0, 3_000, 8_000].map((delay) =>
      setTimeout(() => followUp.request(revalidatorState.current !== "idle"), delay),
    );
    return () => timers.forEach(clearTimeout);
  }, [completedWorkId, followUp]);
  useEffect(() => {
    if (revalidator.state === "idle") followUp.settled();
  }, [revalidator.state, followUp]);
  return {
    selectedDay,
    refreshFetcher,
    refresh,
    startRefresh,
    refreshFailure,
    visibleStatus,
    player,
    trackedPlayer,
    lookup,
    isChecking,
    lookupWait,
    now,
    seasonExpired,
    allHistory,
    history,
    shape,
    gaps,
    leftOn,
    droppedRun,
    todayEnded,
    today,
    openDay,
    pastDay,
    pastDayKey,
  };
}

export { savedDays, legendDayKey, dayEnd };
