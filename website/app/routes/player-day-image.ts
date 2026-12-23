import { normalizePlayerTag } from "../lib/player-tag";
import type { Route } from "./+types/player-day-image";

const NO_STORE = { "Cache-Control": "no-store" };

/**
 * GET /resources/players/:tag/day-image?theme= — today's Legend day card as a
 * PNG, the one picture type every browser can copy. Signed-in users only;
 * while CLASHLENS_DAY_IMAGE_ENABLED is off it does not exist. Each picture is
 * drawn anew, so a user gets only a few a minute, counted by their login: one
 * address can be a whole household or phone network.
 */
export async function loader({ params, request }: Route.LoaderArgs) {
  const refuse = (status: number) => new Response(null, { status, headers: NO_STORE });
  const { getWebsiteConfig, isDayImageEnabled } =
    await import("../server/config.server");
  if (!isDayImageEnabled()) return refuse(404);
  const { readLoginIdentity } = await import("../server/actions.server");
  const config = getWebsiteConfig();
  const identity = config.loginEnabled
    ? await readLoginIdentity(request, config).catch(() => null)
    : null;
  if (identity === null) return refuse(401);

  const tag = normalizePlayerTag(params.tag);
  const theme = new URL(request.url).searchParams.get("theme");
  if (!tag || (theme !== "light" && theme !== "dark")) return refuse(400);

  const { allowDayImage } = await import("../server/abuse.server");
  if (!allowDayImage(`${identity.provider}:${identity.providerSubject}`))
    return refuse(429);

  const { requestJsonRaw } = await import("../services/python-transport.server");
  const { status, payload } = await requestJsonRaw(
    `/v1/players/${encodeURIComponent(tag)}/day-image?theme=${theme}`,
    { method: "GET" },
  ).catch(() => ({ status: 503, payload: null }));
  if (status !== 200 || !(payload instanceof Uint8Array))
    return refuse(status === 404 ? 404 : 503);
  return new Response(Uint8Array.from(payload), {
    headers: {
      ...NO_STORE,
      "Content-Type": "image/png",
      "X-Content-Type-Options": "nosniff",
    },
  });
}
