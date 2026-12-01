import { CallbackError } from "../ui/sign-in";

export { loader } from "./data/auth-discord-callback.server";

export function headers() {
  return { "Cache-Control": "no-store" };
}

export default function DiscordCallback() {
  return <CallbackError provider="Discord" />;
}
