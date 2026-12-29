import type { MetaDescriptor } from "react-router";

import type { RootLoaderData } from "./root-data";

export interface BlogPostSummary {
  slug: string;
  title: string;
  date: string;
  summary: string;
  author: string | null;
  cover: string | null;
  coverAlt: string;
  /** Seen only by the signed-in site owner, never listed in the feed or indexed. */
  draft: boolean;
}

export interface BlogPost extends BlogPostSummary {
  html: string;
}

const blogDateFormatter = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "long",
  year: "numeric",
  timeZone: "UTC",
});

export function formatBlogDate(date: string): string {
  return blogDateFormatter.format(new Date(`${date}T00:00:00Z`));
}

export function absoluteBlogUrl(pathOrUrl: string, origin: string): string {
  return new URL(pathOrUrl, origin).href;
}

interface PageMeta {
  title: string;
  description: string;
  url: string;
  origin: string;
  type: "website" | "article";
  image?: string | null;
  imageAlt?: string;
}

interface BlogPageMeta extends PageMeta {
  publishedDate?: string;
}

/** Page title plus the Open Graph and Twitter tags Discord reads for link previews. */
export function pageMeta(page: PageMeta): MetaDescriptor[] {
  const image = page.image ? absoluteBlogUrl(page.image, page.origin) : null;
  return [
    { title: `${page.title} · Clash Lens` },
    { name: "description", content: page.description },
    { property: "og:site_name", content: "Clash Lens" },
    { property: "og:type", content: page.type },
    { property: "og:title", content: page.title },
    { property: "og:description", content: page.description },
    { property: "og:url", content: page.url },
    ...(image
      ? [
          { property: "og:image", content: image },
          ...(page.imageAlt
            ? [{ property: "og:image:alt", content: page.imageAlt }]
            : []),
        ]
      : []),
    { name: "twitter:card", content: image ? "summary_large_image" : "summary" },
    { name: "twitter:title", content: page.title },
    { name: "twitter:description", content: page.description },
    ...(image ? [{ name: "twitter:image", content: image }] : []),
    { tagName: "link", rel: "canonical", href: page.url },
  ];
}

export type RouteMatches = readonly ({ id: string; loaderData: unknown } | undefined)[];

function rootData(matches: RouteMatches): RootLoaderData | undefined {
  return matches.find((match) => match?.id === "root")?.loaderData as
    RootLoaderData | undefined;
}

export function pictureForLinksWithoutTheirOwn(matches: RouteMatches): string {
  return rootData(matches)?.newLook
    ? "/sundown/og-clashlens.png"
    : "/images/og-clashlens.png";
}

/**
 * The tags for a public page at `path`, with the site's public origin from
 * the root loader. Without it, the settings being unreadable, only the title
 * and description.
 */
export function publicPageMeta(
  matches: RouteMatches,
  page: { path: string; title: string; description: string },
): MetaDescriptor[] {
  const origin = rootData(matches)?.origin;
  if (!origin)
    return [
      { title: `${page.title} · Clash Lens` },
      { name: "description", content: page.description },
    ];
  return pageMeta({
    title: page.title,
    description: page.description,
    url: `${origin}${page.path}`,
    origin,
    type: "website",
    image: pictureForLinksWithoutTheirOwn(matches),
    imageAlt: "The Clash Lens logo",
  });
}

export function blogMeta(page: BlogPageMeta): MetaDescriptor[] {
  return [
    ...pageMeta(page),
    ...(page.publishedDate
      ? [{ property: "article:published_time", content: page.publishedDate }]
      : []),
    {
      tagName: "link",
      rel: "alternate",
      type: "application/rss+xml",
      title: "Clash Lens Blog",
      href: `${page.origin}/blog/rss.xml`,
    },
  ];
}
