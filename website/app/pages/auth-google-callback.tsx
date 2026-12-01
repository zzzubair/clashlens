import { CallbackError } from "../ui/sign-in";

export { loader } from "./data/auth-google-callback.server";

export function headers() {
  return { "Cache-Control": "no-store" };
}

export default function GoogleCallback() {
  return <CallbackError provider="Google" />;
}
