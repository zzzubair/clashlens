import type { PlayerPage } from "../../app/lib/contracts";
import { unpack } from "../../app/lib/packed";
import type { SentPlayer } from "../../app/lib/sent-player";

export function openPlayer(sent: SentPlayer): PlayerPage {
  if (!("saved" in sent)) return sent;
  const { saved, ...rest } = sent;
  return { ...rest, ...unpack(saved) };
}
