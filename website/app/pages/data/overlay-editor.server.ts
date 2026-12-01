import { redirect } from "react-router";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import { type OverlayAccount } from "../../lib/obs-overlay";
import type { Route } from "../+types/overlay-editor";

export interface ObsOverlayLoaderData {
  overlay: OverlayAccount | null;
  /** The site's public address, for the overlay's link. */
  origin: string;
  error: WebsiteErrorResponse | null;
}

/** GET /account/obs-overlay — set up the OBS overlay and copy its private link. */
export async function loader({
  request,
}: Route.LoaderArgs): Promise<ObsOverlayLoaderData> {
  const { requireLogin } = await import("../../server/auth-guard.server");
  const identity = await requireLogin(request);
  const { getWebsiteConfig } = await import("../../server/config.server");
  const origin = getWebsiteConfig().publicOrigin.origin;
  try {
    const { getOverlay } = await import("../../services/obs-overlay.server");
    return { overlay: await getOverlay(identity), origin, error: null };
  } catch (error) {
    const { isAccountNotFoundError } = await import("../../server/actions.server");
    if (isAccountNotFoundError(error)) throw redirect("/account/setup");
    const { safeWebsiteError } = await import("../../server/errors.server");
    return { overlay: null, origin, error: safeWebsiteError(error) };
  }
}
