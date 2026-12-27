import type { EventProperties } from "./analytics";

const POSTHOG_EU = "https://eu.i.posthog.com/e/";
const POSTHOG_JS_VERSION = "1.434.17";
const VISIT_IDLE_MS = 30 * 60_000;
const VISIT_LONGEST_MS = 24 * 60 * 60_000;
const BURST = 100;
const PER_SECOND = 10;

interface Visitor {
  distinct_id: string;
  $device_id: string;
  $sesid?: [lastCount: number | null, visit: string | null, start: number | null];
}

export interface PostHog {
  capture(event: string, properties: EventProperties): void;
  forget(): void;
}

type Store = "localStorage" | "sessionStorage";

function read<T>(store: Store, key: string): T | null {
  try {
    return JSON.parse(window[store].getItem(key) ?? "null") as T | null;
  } catch {
    return null;
  }
}

function keep(store: Store, key: string, value: unknown): boolean {
  try {
    if (value === null) window[store].removeItem(key);
    else window[store].setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

function uuidv7(now: number): string {
  const random = Array.from(crypto.getRandomValues(new Uint8Array(10)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
  const id = now.toString(16).padStart(12, "0") + random;
  const variant = "89ab"[parseInt(id[16], 16) % 4];
  return `${id.slice(0, 8)}-${id.slice(8, 12)}-7${id.slice(13, 16)}-${variant}${id.slice(17, 20)}-${id.slice(20)}`;
}

function gzipUnshrunk(text: string): Uint8Array<ArrayBuffer> {
  const data = new TextEncoder().encode(text);
  let crc = -1;
  for (const byte of data) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
  }
  const file = new Uint8Array(data.length + 23);
  const view = new DataView(file.buffer);
  file.set([0x1f, 0x8b, 8, 0, 0, 0, 0, 0, 0, 255, 1]);
  view.setUint16(11, data.length, true);
  view.setUint16(13, ~data.length, true);
  file.set(data, 15);
  view.setUint32(15 + data.length, ~crc, true);
  view.setUint32(19 + data.length, data.length, true);
  return file;
}

export function startPostHog(token: string): PostHog {
  const visitorKey = `ph_${token}_posthog`;
  const tabKey = `ph_${token}_window_id`;
  const openKey = `ph_${token}_primary_window_exists`;
  let visitor = readVisitor();
  let isSaved = visitor !== null;
  let tab = read("sessionStorage", openKey)
    ? null
    : read<string>("sessionStorage", tabKey);
  let lastCount = 0;
  let allowed = BURST;
  let allowedAt = Date.now();
  let idleCheck: ReturnType<typeof setTimeout> | undefined;

  function readVisitor(): Visitor | null {
    const saved = read<Visitor>("localStorage", visitorKey);
    if (typeof saved?.distinct_id !== "string") return null;
    return Array.isArray(saved.$sesid) ? saved : { ...saved, $sesid: undefined };
  }

  function isIdle(now: number): boolean {
    const last = Math.max(lastCount, visitor?.$sesid?.[0] ?? 0);
    return last > 0 && Math.abs(now - last) > VISIT_IDLE_MS;
  }

  function forget(): void {
    visitor = null;
    isSaved = false;
    tab = null;
    lastCount = 0;
  }

  function readSaved(): Visitor | null {
    const saved = readVisitor();
    const isReplaced = saved ? saved.distinct_id !== visitor?.distinct_id : isSaved;
    if (isReplaced) {
      forget();
      visitor = saved;
      isSaved = saved !== null;
    }
    return saved;
  }

  function checkForIdleLater(): void {
    clearTimeout(idleCheck);
    idleCheck = setTimeout(() => {
      const saved = readSaved();
      visitor = saved ?? visitor;
      if (!isIdle(Date.now())) return checkForIdleLater();
      lastCount = 0;
      if (visitor) visitor = { ...visitor, $sesid: [null, null, null] };
      if (saved) keep("localStorage", visitorKey, visitor);
    }, VISIT_IDLE_MS * 1.1);
  }

  checkForIdleLater();
  keep("sessionStorage", tabKey, tab);
  if (visitor) keep("sessionStorage", openKey, true);
  window.addEventListener("beforeunload", () => keep("sessionStorage", openKey, null));

  return {
    capture(event, labels) {
      if (navigator.webdriver || /headless/i.test(navigator.userAgent)) return;
      const now = Date.now();
      allowed = Math.min(BURST, allowed + ((now - allowedAt) / 1000) * PER_SECOND);
      allowedAt = now;
      if (allowed < 1) return;
      allowed--;

      readSaved();
      const [, openVisit, openedAt] = visitor?.$sesid ?? [];
      const goesOn =
        openVisit &&
        !isIdle(now) &&
        Math.abs(now - (openedAt ?? now)) <= VISIT_LONGEST_MS;
      const visit = goesOn ? openVisit : uuidv7(now);
      const start = (goesOn && openedAt) || now;
      tab = (goesOn && tab) || uuidv7(now);
      const id = visitor?.distinct_id ?? uuidv7(now);
      const device = visitor?.$device_id ?? id;
      visitor = { distinct_id: id, $device_id: device, $sesid: [now, visit, start] };
      lastCount = now;
      isSaved = keep("localStorage", visitorKey, visitor);
      keep("sessionStorage", tabKey, tab);
      checkForIdleLater();

      const uuid = uuidv7(now);
      const timestamp = new Date(now).toISOString();
      const properties = {
        token,
        distinct_id: id,
        $device_id: device,
        $session_id: visit,
        $window_id: tab,
        $lib: "web",
        $lib_version: POSTHOG_JS_VERSION,
        $insert_id: uuid.replaceAll("-", "").slice(-16),
        $time: now / 1000,
        $host: window.location.host,
        $process_person_profile: false,
        ...labels,
        $geoip_disable: true,
      };
      const message = {
        api_key: token,
        batch: [{ uuid, event, properties, timestamp }],
        sent_at: timestamp,
      };
      void fetch(POSTHOG_EU, {
        method: "POST",
        headers: { "Content-Type": "text/plain" },
        body: gzipUnshrunk(JSON.stringify(message)),
        keepalive: true,
        referrerPolicy: "strict-origin",
      }).catch(() => {});
    },
    forget() {
      forget();
      clearTimeout(idleCheck);
    },
  };
}
