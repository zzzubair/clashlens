import { useLoaderData } from "react-router";
import type { AccountLoaderData } from "./data/account.server";
import { PageHead } from "../ui/page-head";
import { Notice } from "../ui/parts";

export { loader } from "./data/account.server";

export function meta() {
  return [{ title: "Your account · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

/** /account sends a Clasher on to their profile; this shows only when that fails. */
export default function AccountPage() {
  const page = useLoaderData() as AccountLoaderData;
  return (
    <main id="main-content" tabIndex={-1}>
      <PageHead title="Your profile could not be loaded" />
      <div className="wrap form-page">
        {page.error ? <Notice tone="bad">{page.error.error.message}</Notice> : null}
        <div>
          <a className="btn btn-sky" href="/account">
            Try again
          </a>
        </div>
      </div>
    </main>
  );
}
