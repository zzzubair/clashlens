import type { SignInPageData } from "../../server/sign-in-page.server";
import type { Route } from "../+types/login";

/**
 * GET /login — sign in to an existing account with Google or Discord. An
 * existing valid browser login skips straight to the validated return path
 * (or /account). `?none=google` (or discord) comes back from a sign-in that
 * no account uses, and asks whether to make one instead of making it.
 */
export async function loader({ request }: Route.LoaderArgs): Promise<SignInPageData> {
  const { loadSignInPage } = await import("../../server/sign-in-page.server");
  return loadSignInPage(request, "login");
}
