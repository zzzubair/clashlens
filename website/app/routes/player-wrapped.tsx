import {
  Form,
  Link,
  data as answer,
  redirect,
  useLoaderData,
  useNavigate,
  useSearchParams,
  type UIMatch,
} from "react-router";

import type { BackHandle } from "../components/BackLink";
import { ErrorNotice } from "../components/ErrorNotice";
import { WrappedDeck } from "../components/WrappedDeck";
import { SLIDE_TITLES, SlideContent } from "../components/WrappedSlides";
import { pageMeta, pictureForLinksWithoutTheirOwn } from "../lib/blog";
import type { WebsiteErrorResponse } from "../lib/contracts";
import { canonicalPlayerPath, normalizePlayerTag } from "../lib/player-tag";
import { seasonDates } from "../lib/season-end";
import {
  knownStars,
  percent,
  storySlides,
  wrappedPath,
  type Wrapped,
} from "../lib/wrapped";
import type { Route } from "./+types/player-wrapped";
import "../wrapped.css";

export interface WrappedLoaderData {
  tag: string | null;
  wrapped: Wrapped | null;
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

export async function loader({
  request,
  params,
}: Route.LoaderArgs): Promise<WrappedLoaderData> {
  const { isSeasonWrappedEnabled } = await import("../server/config.server");
  if (!isSeasonWrappedEnabled()) throw answer(null, { status: 404 });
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

export function meta({ loaderData, matches }: Route.MetaArgs) {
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
          ? `Three stars on ${percent(story.league.offense.yours)} of ${knownStars(story.season.attackStars).toLocaleString("en-US")} attacks with known stars.`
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
    image: pictureForLinksWithoutTheirOwn(matches),
    imageAlt: "The Clash Lens logo",
  });
}

export default function PlayerWrappedRoute() {
  const data = useLoaderData<typeof loader>();
  const [search] = useSearchParams();
  const wrapped = data.wrapped;
  const story = wrapped?.story;
  const all = search.get("view") === "all";
  const picker =
    wrapped && story && wrapped.seasons.length > 1 ? (
      <SeasonPicker wrapped={wrapped} selected={story.season.seasonId} all={all} />
    ) : null;
  if (wrapped && story && !all)
    return (
      <WrappedDeck
        key={story.season.seasonId}
        wrapped={wrapped}
        story={story}
        picker={picker}
      />
    );
  return (
    <main id="main-content" tabIndex={-1} className="page-shell wr-page">
      {wrapped && story ? (
        <>
          <div className="wr-all-bar">
            {picker}
            <Link
              className="button button-primary"
              to={wrappedPath(wrapped.tag, story.season.seasonId)}
            >
              Play the story
            </Link>
          </div>
          {storySlides(story).map((slide) => (
            <section
              key={slide}
              className="wr-card lk-sign"
              aria-labelledby={`wr-${slide}`}
            >
              <h2 className="wr-kicker" id={`wr-${slide}`}>
                {SLIDE_TITLES[slide]}
              </h2>
              <SlideContent slide={slide} wrapped={wrapped} story={story} />
            </section>
          ))}
        </>
      ) : (
        <section className="wr-card wr-empty lk-sign">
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

function SeasonPicker({
  wrapped,
  selected,
  all,
}: {
  wrapped: Wrapped;
  selected: string;
  all: boolean;
}) {
  const navigate = useNavigate();
  return (
    <Form method="get" action={wrappedPath(wrapped.tag)} className="wr-picker">
      {all ? <input type="hidden" name="view" value="all" /> : null}
      <label>
        <span className="sr-only">Season</span>
        <select
          name="season"
          value={selected}
          onChange={(event) =>
            void navigate(
              `${wrappedPath(wrapped.tag, event.currentTarget.value)}${all ? "&view=all" : ""}`,
              { replace: true },
            )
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
