import { useEffect, useState } from "react";
import { useNavigation, type DataRouter } from "react-router";

import { RETRY_DEADLINE_MS } from "../lib/keep-page";
import {
  offerTryAgain,
  openingPage,
  tryAgain,
  useStalledPageRouter,
} from "../lib/stalled-page";

export function StalledPage() {
  const router = useStalledPageRouter();
  const page = openingPage(useNavigation());
  return router && page !== null ? (
    <TryAgain key={page} page={page} router={router} />
  ) : null;
}

function TryAgain({ page, router }: { page: string; router: DataRouter }) {
  const [step, setStep] = useState<"waiting" | "offered" | "trying">("waiting");
  useEffect(() => {
    if (step === "offered") return;
    const timer = setTimeout(() => setStep("offered"), RETRY_DEADLINE_MS);
    return () => clearTimeout(timer);
  }, [step]);
  const shown = step !== "waiting";
  useEffect(
    () => (shown ? offerTryAgain(page, () => setStep("offered")) : undefined),
    [shown, page],
  );
  if (!shown) return null;
  const trying = step === "trying";
  return (
    <div className="page-stalled">
      <p role="alert">Page still loading</p>
      <button
        type="button"
        className="button button-secondary"
        aria-disabled={trying}
        onClick={() => {
          if (trying) return;
          setStep("trying");
          tryAgain(router);
        }}
      >
        {trying ? "Trying again…" : "Try again"}
      </button>
    </div>
  );
}
