import { useLoaderData } from "react-router";
import type { SignInPageData } from "../server/sign-in-page.server";
import { SignInView } from "../ui/sign-in";

export { loader } from "./data/signup.server";

export function meta() {
  return [{ title: "Create account · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

export default function Page() {
  return <SignInView data={useLoaderData() as SignInPageData} mode="signup" />;
}
