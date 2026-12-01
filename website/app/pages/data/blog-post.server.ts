import { data } from "react-router";
import { type BlogPost } from "../../lib/blog";
import type { Route } from "../+types/blog-post";

export interface BlogPostLoaderData {
  post: BlogPost;
  origin: string;
}

/** GET /blog/:slug — one post; unknown slugs, and drafts unless the owner is signed in, are a 404. */
export async function loader({
  params,
  request,
}: Route.LoaderArgs): Promise<BlogPostLoaderData> {
  const { blogOrigin, visibleBlogPosts } = await import("../../server/blog.server");
  const post = (await visibleBlogPosts(request)).find(
    (candidate) => candidate.slug === params.slug,
  );
  if (!post) throw data(null, { status: 404 });
  return { post, origin: await blogOrigin(request) };
}
