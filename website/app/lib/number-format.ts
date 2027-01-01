export function formatNumber(value: number, digits?: number): string {
  const size = Math.abs(value);
  if (!(size < 1e12) || (size > 0 && size < 1e-6))
    return value.toLocaleString("en-GB", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  const places = digits ?? 3;
  const [whole, part = ""] = String(size).split(".");
  const kept = Number(whole + part.slice(0, places).padEnd(places, "0"));
  const text = String(part[places] >= "5" ? kept + 1 : kept).padStart(places + 1, "0");
  const point = text.length - places;
  const grouped = text.slice(0, point).replace(/\B(?=(?:\d{3})+$)/g, ",");
  const fraction =
    digits === undefined ? text.slice(point).replace(/0+$/, "") : text.slice(point);
  const sign = value < 0 || Object.is(value, -0) ? "-" : "";
  return sign + grouped + (fraction && `.${fraction}`);
}

/** Signed counts keep each view's existing zero and precision. */
export function signedNumber(
  value: number,
  { digits, zero = "0" }: { digits?: number; zero?: string } = {},
): string {
  const text = formatNumber(Math.abs(value), digits);
  return value > 0
    ? `+${text}`
    : value < 0
      ? `−${text}`
      : digits === undefined
        ? zero
        : text;
}

/** A signed number rounded to `digits` places; "–" when unknown. */
export function signedOr(value: number | null, digits = 0): string {
  if (value === null || !Number.isFinite(value)) return "–";
  const rounded = Number(value.toFixed(digits));
  return signedNumber(rounded, { digits });
}

export function formatCount(value: number | null): string {
  return value === null ? "Unknown" : formatNumber(value || 0);
}

export function formatSigned(value: number | null): string {
  if (value === null) return "Unknown";
  return signedNumber(value || 0);
}

export function valueTone(value: number | null): string {
  if (value === null || value === 0) return "score-neutral";
  return value > 0 ? "score-positive" : "score-negative";
}

export const signedSide = (value: number | null, sign: 1 | -1, digits = 0) =>
  value === null
    ? "Unavailable"
    : value === 0
      ? "0"
      : `${sign > 0 ? "+" : "−"}${formatNumber(value, digits)}`;

export function signedAverage(value: number, negative: boolean, digits: number): string {
  const text = formatNumber(Math.abs(value), digits);
  return value === 0 ? text : `${negative ? "−" : "+"}${text}`;
}
