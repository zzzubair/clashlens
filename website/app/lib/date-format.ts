const MONTHS =
  "January February March April May June July August September October November December".split(
    " ",
  );
const WEEKDAYS = "Sun Mon Tue Wed Thu Fri Sat".split(" ");

export function utcMonth(value: string | number | Date): string {
  return MONTHS[new Date(value).getUTCMonth()]?.slice(0, 3) ?? "Invalid Date";
}

export function utcDate(
  value: string | number | Date,
  {
    weekday = false,
    year = false,
    longMonth = false,
  }: { weekday?: boolean; year?: boolean; longMonth?: boolean } = {},
): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Invalid Date";
  const month = longMonth ? MONTHS[date.getUTCMonth()] : utcMonth(date);
  const day = `${date.getUTCDate()} ${month}${year ? ` ${date.getUTCFullYear()}` : ""}`;
  return weekday ? `${WEEKDAYS[date.getUTCDay()]}${year ? "," : ""} ${day}` : day;
}

export function dayRange(starts: string[]): string | null {
  const first = starts.at(0);
  const last = starts.at(-1);
  if (first === undefined || last === undefined) return null;
  const day = (start: string) => new Date(start).getUTCDate();
  return utcMonth(first) === utcMonth(last)
    ? `${day(first)}–${day(last)} ${utcMonth(last)}`
    : `${day(first)} ${utcMonth(first)} – ${day(last)} ${utcMonth(last)}`;
}
