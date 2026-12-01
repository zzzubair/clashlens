import type { SignInPageData } from "../../server/sign-in-page.server";
import type { Route } from "../+types/signup";

/**
 * GET /signup — make a new account with Google or Discord, then choose a
 * username. It remembers where the Clasher was going, and someone already
 * signed in to an account goes straight there.
 */
export async function loader({ request }: Route.LoaderArgs): Promise<SignInPageData> {
  const { loadSignInPage } = await import("../../server/sign-in-page.server");
  return loadSignInPage(request, "signup");
}
