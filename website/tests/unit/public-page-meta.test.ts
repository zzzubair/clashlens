import { describe, expect, it } from "vitest";
import { meta as frontPageMeta } from "../../app/pages/home";
import { meta as rootMeta } from "../../app/root";

const ORIGIN = "https://clashlens.net";
const matches = (origin: string | null) => [{ id: "root", loaderData: { origin } }];

type AnyMeta = (args: never) => unknown;
function tags(meta: AnyMeta, args: Record<string, unknown>) {
  return (meta as (args: unknown) => Record<string, string>[])({
    location: { pathname: "/", search: "" },
    matches: matches(ORIGIN),
    ...args,
  });
}

describe("public page tags", () => {
  it("names a signed-in dashboard without a canonical address", () => {
    expect(tags(frontPageMeta, { loaderData: { kind: "dashboard" } })).toEqual([
      { title: "Dashboard · Clash Lens" },
    ]);
  });
});

describe("not-found page", () => {
  it("is titled Page not found and kept out of search engines", () => {
    const notFound = { status: 404, statusText: "Not Found", internal: true, data: "" };
    expect(tags(rootMeta, { error: notFound })).toEqual([
      { title: "Page not found · Clash Lens" },
      { name: "robots", content: "noindex" },
    ]);
    expect(tags(rootMeta, { error: undefined })[0]).toEqual({ title: "Clash Lens" });
  });
});
