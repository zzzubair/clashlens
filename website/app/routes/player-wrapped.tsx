import {
  Form,
  Link,
  redirect,
  useLoaderData,
  useNavigate,
  type UIMatch,
} from "react-router";

import type { BackHandle } from "../components/BackLink";
import { ErrorNotice } from "../components/ErrorNotice";
import { SeasonWrapped } from "../components/SeasonWrapped";
import { pageMeta } from "../lib/blog";
import type { WebsiteErrorResponse } from "../lib/contracts";
import { canonicalPlayerPath, normalizePlayerTag } from "../lib/player-tag";
import { seasonDates } from "../lib/season-end";
import { percent, wrappedPath, type Wrapped } from "../lib/wrapped";
import type { Route } from "./+types/player-wrapped";
import "../wrapped.css";

export interface WrappedLoaderData {
  tag: string | null;
  wrapped: Wrapped | null;
  /** "player" or "season" when that one is not found. */
  missing: "player" | "season" | null;
  error: WebsiteErrorResponse | null;
  origin: string | null;
}

export const handle: BackHandle = {
  back: (match: UIMatch) => {
    const tag = (match.loaderData as WrappedLoaderData | undefined)?.tag;
    return tag ? { to: canonicalPlayerPath(tag), label: "Player" } : null;
  },
};

/**
 * GET /players/:tag/wrapped — a player's finished Season, card by card, the
 * newest one whose official final rank is saved, or `?season=` another one.
 * Public, so shared links open for anyone.
 */
export async function loader({
  request,
  params,
}: Route.LoaderArgs): Promise<WrappedLoaderData> {
  const tag = normalizePlayerTag(params.tag ?? "");
  if (tag === null)
    return { tag: null, wrapped: null, missing: "player", error: null, origin: null };
  const url = new URL(request.url);
  const path = `${canonicalPlayerPath(tag)}/wrapped`;
  if (url.pathname.replace(/\.data$/, "") !== path)
    throw redirect(`${path}${url.search}`, { status: 301 });
  const season = url.searchParams.get("season");
  const seasonId = season && /^\d{1,20}$/.test(season) ? season : null;
  const [{ getWrapped }, { blogOrigin }] = await Promise.all([
    import("../services/wrapped.server"),
    import("../server/blog.server"),
  ]);
  const origin = await blogOrigin(request);
  try {
    return {
      tag,
      wrapped: await getWrapped(tag, seasonId),
      missing: null,
      error: null,
      origin,
    };
  } catch (cause) {
    const payload = (cause as { status?: number; payload?: { error?: string } }) ?? {};
    if (payload.status === 404)
      return {
        tag,
        wrapped: null,
        missing: payload.payload?.error === "season_not_found" ? "season" : "player",
        error: null,
        origin,
      };
    const { safeWebsiteError } = await import("../server/errors.server");
    return { tag, wrapped: null, missing: null, error: safeWebsiteError(cause), origin };
  }
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

// Link previews name the player, the Season and how it went.
export function meta({ loaderData }: Route.MetaArgs) {
  const tag = loaderData?.tag;
  if (!tag) return [{ title: "Season Wrapped · Clash Lens" }];
  const wrapped = loaderData.wrapped;
  const story = wrapped?.story;
  const name = wrapped?.name?.trim() || tag;
  const title = story
    ? `${name}'s Season Wrapped · ${seasonDates(story.season)}`
    : `${name}'s Season Wrapped`;
  const description = story
    ? [
        `Finished #${story.season.officialFinalRank.toLocaleString("en-US")}` +
          (story.season.finalTrophies === null
            ? "."
            : ` on ${story.season.finalTrophies.toLocaleString("en-US")} trophies.`),
        `${story.persona.name}: ${story.persona.reason}`,
        story.league.offense?.yours != null
          ? `${percent(story.league.offense.yours)} three-star rate.`
          : null,
      ]
        .filter(Boolean)
        .join(" ")
    : "A Legend League Season, card by card, on Clash Lens.";
  if (!loaderData.origin) return [{ title: `${title} · Clash Lens` }];
  return pageMeta({
    title,
    description,
    url: `${loaderData.origin}${wrappedPath(tag, story?.season.seasonId)}`,
    origin: loaderData.origin,
    type: "website",
    image: "/images/og-clashlens.png",
    imageAlt: "The Clash Lens logo",
  });
}

export default function PlayerWrappedRoute() {
  const data = useLoaderData<typeof loader>();
  const wrapped = data.wrapped;
  return (
    <main id="main-content" tabIndex={-1} className="page-shell wr-page">
      {wrapped && wrapped.seasons.length > 1 && wrapped.story ? (
        <SeasonPicker wrapped={wrapped} selected={wrapped.story.season.seasonId} />
      ) : null}
      {wrapped?.story ? (
        <SeasonWrapped wrapped={wrapped} story={wrapped.story} />
      ) : (
        <section className="wr-card wr-empty">
          <h1>{emptyTitle(data)}</h1>
          <p>{emptyLine(data)}</p>
          {data.error ? <ErrorNotice error={data.error} /> : null}
          {wrapped && wrapped.seasons.length > 0 ? (
            <p>
              <Link to={wrappedPath(wrapped.tag)}>Open the newest Season Wrapped</Link>
            </p>
          ) : null}
          {data.tag && data.missing !== "player" ? (
            <p>
              <Link to={canonicalPlayerPath(data.tag)}>Back to the player</Link>
            </p>
          ) : null}
        </section>
      )}
    </main>
  );
}

function emptyTitle(data: WrappedLoaderData): string {
  if (data.missing === "player") return "Player not found";
  if (data.missing === "season") return "Season not found";
  if (data.error) return "Season Wrapped could not load";
  return data.wrapped?.waiting.length
    ? "Season Wrapped isn't ready yet"
    : "No Season Wrapped yet";
}

function emptyLine(data: WrappedLoaderData): string {
  if (data.missing === "player")
    return "Clash Lens has no saved Legend days for this tag.";
  if (data.missing === "season")
    return "This player has no finished Season with that id.";
  if (data.error) return "Try again in a minute.";
  return data.wrapped?.waiting.length
    ? "Waiting for your official final rank from Clash of Clans."
    : "Wrapped opens once a Season you played in Legend I has ended.";
}

/** Every finished Season Wrapped covers, newest first. */
function SeasonPicker({ wrapped, selected }: { wrapped: Wrapped; selected: string }) {
  const navigate = useNavigate();
  return (
    <Form method="get" action={wrappedPath(wrapped.tag)} className="wr-picker">
      <label className="filter-field">
        <span className="sr-only">Season</span>
        <select
          name="season"
          value={selected}
          onChange={(event) =>
            void navigate(wrappedPath(wrapped.tag, event.currentTarget.value), {
              replace: true,
            })
          }
        >
          {wrapped.seasons.map((season) => (
            <option key={season.seasonId} value={season.seasonId}>
              {seasonDates(season)}
            </option>
          ))}
        </select>
      </label>
      <noscript>
        <button type="submit">Show Season</button>
      </noscript>
    </Form>
  );
}
