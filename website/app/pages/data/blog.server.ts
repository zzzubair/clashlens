import { type BlogPostSummary } from "../../lib/blog";
import type { Route } from "../+types/blog";

export interface BlogIndexLoaderData {
  posts: BlogPostSummary[];
  origin: string;
}

/** GET /blog — every published post, newest first, plus drafts for the site owner. */
export async function loader({
  request,
}: Route.LoaderArgs): Promise<BlogIndexLoaderData> {
  const { blogOrigin, summarizeBlogPost, visibleBlogPosts } =
    await import("../../server/blog.server");
  return {
    posts: (await visibleBlogPosts(request)).map(summarizeBlogPost),
    origin: await blogOrigin(request),
  };
}
