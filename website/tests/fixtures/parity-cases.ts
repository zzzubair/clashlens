import file from "../../../testdata/w6-presentation-parity.json";

type Case = {
  rule: string;
  args: unknown[];
  kwargs: Record<string, unknown>;
  expected: unknown;
};

const shared: unknown[] = file.shared;

function whole(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(whole);
  if (value === null || typeof value !== "object") return value;
  const { "=": use, ...changes } = value as Record<string, unknown>;
  const own = Object.entries(changes).map(([key, item]) => [key, whole(item)]);
  if (use === undefined) return Object.fromEntries(own);
  if (!(Number(use) in shared)) throw new Error(`No shared part ${String(use)}`);
  const base = whole(shared[use as number]);
  return own.length ? { ...(base as object), ...Object.fromEntries(own) } : base;
}

export default whole(file.cases) as Case[];
