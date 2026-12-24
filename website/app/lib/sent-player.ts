import { useMemo } from "react";
import type { PlayerPage } from "./contracts";
import { pack, useUnpacked, type Packed } from "./packed";

type ReadEachTime = Pick<PlayerPage, "tag" | "trackingState" | "calendar" | "profile">;
type SavedRest = Omit<PlayerPage, keyof ReadEachTime>;

export type SentPlayer = PlayerPage | (ReadEachTime & { saved: Packed<SavedRest> });

export function sendPlayer({
  tag,
  trackingState,
  calendar,
  profile,
  ...saved
}: PlayerPage): SentPlayer {
  return { tag, trackingState, calendar, profile, saved: pack(saved) };
}

export function useSentPlayer(sent: SentPlayer | null): PlayerPage | null {
  const saved = useUnpacked<SavedRest | null>(
    sent && "saved" in sent ? sent.saved : null,
  );
  return useMemo(
    () => (sent && saved ? { ...sent, ...saved } : (sent as PlayerPage | null)),
    [sent, saved],
  );
}
