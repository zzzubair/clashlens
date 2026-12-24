const formats = new Map<string, Intl.NumberFormat>();

function formatNumber(value: number, locale: string, digits?: number): string {
  const key = `${locale} ${digits}`;
  let format = formats.get(key);
  if (!format) {
    format = new Intl.NumberFormat(locale, {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
    formats.set(key, format);
  }
  return format.format(value);
}

/** Signed counts keep each view's existing zero, precision and locale. */
export function signedNumber(
  value: number,
  {
    locale = "en-US",
    digits,
    zero = "0",
  }: { locale?: string; digits?: number; zero?: string } = {},
): string {
  const text = formatNumber(Math.abs(value), locale, digits);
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
  return value === null ? "Unknown" : formatNumber(value || 0, "en-GB");
}

export function formatSigned(value: number | null): string {
  if (value === null) return "Unknown";
  return signedNumber(value || 0, { locale: "en-GB" });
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
      : `${sign > 0 ? "+" : "−"}${formatNumber(value, "en-GB", digits)}`;

export function signedAverage(value: number, negative: boolean, digits: number): string {
  const text = formatNumber(Math.abs(value), "en-US", digits);
  return value === 0 ? text : `${negative ? "−" : "+"}${text}`;
}
