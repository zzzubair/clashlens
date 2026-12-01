import { useLoaderData } from "react-router";
import type { SignInPageData } from "../server/sign-in-page.server";
import { SignInView } from "../ui/sign-in";

export { loader } from "./data/login.server";

export function meta() {
  return [{ title: "Sign in · Clash Lens" }];
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

export default function Page() {
  return <SignInView data={useLoaderData() as SignInPageData} mode="login" />;
}
