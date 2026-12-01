import { useLoaderData } from "react-router";
import type { BlogPostLoaderData } from "./data/blog-post.server";
import { blogMeta, formatBlogDate } from "../lib/blog";
import { PageHead } from "../ui/page-head";
import "./blog.css";

export { loader } from "./data/blog-post.server";

export function meta({ loaderData }: { loaderData?: BlogPostLoaderData }) {
  if (!loaderData) return [{ title: "Page not found · Clash Lens" }];
  const { post, origin } = loaderData;
  const tags = blogMeta({
    title: post.title,
    description: post.summary,
    url: `${origin}/blog/${post.slug}`,
    origin,
    type: "article",
    image: post.cover,
    imageAlt: post.coverAlt,
    publishedDate: post.date,
  });
  return post.draft ? [...tags, { name: "robots", content: "noindex" }] : tags;
}

export default function BlogPostPage() {
  const { post } = useLoaderData() as BlogPostLoaderData;
  return (
    <main id="main-content" tabIndex={-1}>
      <article aria-labelledby="bp-title">
        <PageHead
          title={<span id="bp-title">{post.title}</span>}
          back={{ to: "/blog", label: "Blog" }}
        >
          <p className="t-small">
            <time dateTime={post.date}>{formatBlogDate(post.date)}</time>
            {post.author ? ` · ${post.author}` : null}
            {post.draft ? " · Draft" : null}
          </p>
        </PageHead>
        <div className="wrap bl">
          {post.cover ? (
            <img className="bp-cover" src={post.cover} alt={post.coverAlt} />
          ) : null}
          {/* Rendered on the server from the blog folder's Markdown with raw HTML removed. */}
          <div className="prose" dangerouslySetInnerHTML={{ __html: post.html }} />
        </div>
      </article>
    </main>
  );
}
