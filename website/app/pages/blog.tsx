import { Link, useLoaderData } from "react-router";
import type { BlogIndexLoaderData } from "./data/blog.server";
import { blogMeta, formatBlogDate } from "../lib/blog";
import { PageHead } from "../ui/page-head";
import "./blog.css";

export { loader } from "./data/blog.server";

export function meta({ loaderData }: { loaderData?: BlogIndexLoaderData }) {
  if (!loaderData) return [{ title: "Blog · Clash Lens" }];
  return blogMeta({
    title: "Blog",
    description: "What Clash Lens data shows about Legend League.",
    url: `${loaderData.origin}/blog`,
    origin: loaderData.origin,
    type: "website",
  });
}

export default function BlogPage() {
  const { posts } = useLoaderData() as BlogIndexLoaderData;
  return (
    <main id="main-content" tabIndex={-1}>
      <PageHead title="Blog" lede="What the data shows about Legend League." />
      <div className="wrap bl">
        {posts.length === 0 ? (
          <div className="empty">
            <p className="t-title">First post coming soon</p>
            <p className="lede">We are writing up what the data shows.</p>
          </div>
        ) : (
          <ol className="bl-list">
            {posts.map((p) => (
              <li key={p.slug}>
                <article>
                  <p className="t-small">
                    <time dateTime={p.date}>{formatBlogDate(p.date)}</time>
                    {p.draft ? " · Draft" : null}
                  </p>
                  <h2 className="t-title">
                    <Link to={`/blog/${p.slug}`}>{p.title}</Link>
                  </h2>
                  <p className="lede">{p.summary}</p>
                </article>
              </li>
            ))}
          </ol>
        )}
        <a className="link-btn" href="/blog/rss.xml">
          RSS feed
        </a>
      </div>
    </main>
  );
}
