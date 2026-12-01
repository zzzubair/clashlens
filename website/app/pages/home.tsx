import { useLoaderData, type ShouldRevalidateFunctionArgs } from "react-router";
import type { DashboardLoaderData } from "../lib/dashboard-data";
import { VIEW_AS_PARAM, isDashboardSave } from "../lib/dashboard";
import { publicPageMeta } from "../lib/blog";
import type { Route } from "./+types/home";
import { FrontPage } from "./front";
import { Dashboard, DashboardError } from "./dashboard";
import "./front.css";
import "./dashboard.css";

export { loader, action } from "./data/home.server";

export function meta({ loaderData, matches }: Route.MetaArgs) {
  return loaderData?.kind === "signed-out"
    ? publicPageMeta(matches, {
        path: "/",
        title: "Clash of Clans Legend League tracker",
        description:
          "Legend League results, rankings and armies for all Legend I Players.",
      })
    : [{ title: "Dashboard · Clash Lens" }];
}

// Never kept by Cloudflare or any other shared cache: View as above all.
export function headers() {
  return { "Cache-Control": "private, no-store" };
}

/** Same rules as before: a switch of player always reloads, a save never does. */
export function shouldRevalidate({
  currentUrl,
  nextUrl,
  formMethod,
  formAction,
  defaultShouldRevalidate,
}: ShouldRevalidateFunctionArgs) {
  for (const name of ["player", VIEW_AS_PARAM])
    if (currentUrl.searchParams.get(name) !== nextUrl.searchParams.get(name)) return true;
  if (isDashboardSave(formMethod, formAction)) return false;
  if (
    formMethod ||
    currentUrl.pathname !== nextUrl.pathname ||
    currentUrl.href === nextUrl.href
  )
    return defaultShouldRevalidate;
  return false;
}

export default function Home() {
  const data = useLoaderData() as DashboardLoaderData;
  if (data.kind === "signed-out") return <FrontPage data={data} />;
  if (data.kind === "error")
    return <DashboardError>{data.error.error.message}</DashboardError>;
  return <Dashboard data={data} />;
}
