import { useMemo } from "react";

export interface Packed<T> {
  packed: string;
  holds?: T;
}

type Table = [keys: string[], ...columns: unknown[][]];

const LIST = -1;

export function pack<T>(value: T): Packed<T> {
  const tables: Table[] = [];
  const tableByKeys = new Map<string, number>();
  const rowsUsed: number[] = [];
  const placeOf = new Map<object, [table: number, repeatOfRow: number]>();

  const putObject = (item: object) => {
    const known = placeOf.get(item);
    if (known) return known;
    const entries = Object.entries(item).filter(([, field]) => field !== undefined);
    const keys = entries.map(([key]) => key);
    const name = JSON.stringify(keys);
    const table = tableByKeys.get(name) ?? tables.length;
    if (table === tables.length) {
      tableByKeys.set(name, table);
      tables.push([keys, ...keys.map(() => [])]);
      rowsUsed.push(0);
    }
    const row = rowsUsed[table]++;
    placeOf.set(item, [table, -1 - row]);
    const [, ...columns] = tables[table];
    entries.forEach(([, field], index) => (columns[index][row] = put(field)));
    return [table];
  };
  const putList = (items: unknown[]) => {
    const places = items.map(put);
    const [first] = places;
    const table = Array.isArray(first) && first.length === 1 ? first[0] : LIST;
    const rows =
      table !== LIST &&
      places.length > 1 &&
      places.every(
        (place) => Array.isArray(place) && place.length === 1 && place[0] === table,
      );
    return rows ? [table, places.length] : [LIST, ...places];
  };
  const put = (item: unknown): unknown =>
    Array.isArray(item)
      ? putList(item)
      : typeof item === "object" && item !== null
        ? putObject(item)
        : item;

  const root = put(value);
  return { packed: JSON.stringify([root, tables]) };
}

export function packForPage<T>(request: Request, value: T): T | Packed<T> {
  return isPageRead(request) ? value : pack(value);
}

export function isPageRead(request: Request): boolean {
  return new URL(request.url).pathname.endsWith(".data");
}

export function unpack<T>(sent: T | Packed<T>): T {
  if (!isPacked(sent)) return sent;
  const [root, tables] = JSON.parse(sent.packed) as [unknown, Table[]];
  const made: unknown[][] = tables.map(() => []);

  const nextRow = (table: number) => {
    const [keys, ...columns] = tables[table];
    const row = made[table].push(null) - 1;
    made[table][row] = Object.fromEntries(
      keys.map((key, index) => [key, get(columns[index][row])]),
    );
    return made[table][row];
  };
  const get = (place: unknown): unknown => {
    if (!Array.isArray(place)) return place;
    const [table, count] = place as [number, number | undefined];
    if (table === LIST) return place.slice(1).map(get);
    if (count === undefined) return nextRow(table);
    if (count < 0) return made[table][-1 - count];
    return Array.from({ length: count }, () => nextRow(table));
  };
  return get(root) as T;
}

function isPacked<T>(sent: T | Packed<T>): sent is Packed<T> {
  return typeof sent === "object" && sent !== null && "packed" in sent;
}

export function useUnpacked<T>(sent: T | Packed<T>): T {
  const text = isPacked(sent) ? sent.packed : null;
  const unpacked = useMemo(
    () => (text === null ? null : unpack<T>({ packed: text })),
    [text],
  );
  return isPacked(sent) ? (unpacked as T) : sent;
}
