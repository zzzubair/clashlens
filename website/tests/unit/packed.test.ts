import { describe, expect, it } from "vitest";
import { pack, packForPage, unpack } from "../../app/lib/packed";
import { sendPlayer } from "../../app/lib/sent-player";
import { openPlayer } from "../fixtures/open-player";
import { worstCasePlayer } from "../fixtures/player-worst-case";

const NOW = Date.parse("2026-10-08T12:00:00Z");

describe("packed page data", () => {
  it.each([
    ["nothing", null],
    ["an empty list and object", { list: [], object: {} }],
    ["one row", [{ rank: 1 }]],
    ["rows with the same fields", [{ rank: 1 }, { rank: 2 }, { rank: null }]],
    ["rows with different fields", [{ rank: 1 }, { rank: 2, clan: "Owls" }, 3, null]],
    [
      "the same fields in another order",
      [
        { a: 1, b: 2 },
        { b: 3, a: 4 },
        { a: 5, b: 6 },
      ],
    ],
    ["field names holding a comma", [{ "a,b": 1 }, { a: 1, b: 2 }]],
    [
      "lists of numbers that look like places",
      { days: [0, 2], pair: [[0], [0, -1], [-1, 5]] },
    ],
    ["empty lists in a list", { all: [[], []], some: [[], [1], []] }],
    ["a field named __proto__", JSON.parse('{"__proto__":{"rank":1},"tag":"#2PP"}')],
    ["rows inside rows of the same kind", { name: "a", next: { name: "b", next: null } }],
    ["words, signs and emoji", [{ name: 'Nova "⚔️" \\ </script>' }, { name: "" }]],
  ])("opens to what was packed: %s", (_, value) => {
    expect(JSON.stringify(unpack(pack(value)))).toBe(JSON.stringify(value));
  });

  it("sends an object used twice once, and opens both to the same one", () => {
    const day = { start: "2026-10-08", battles: [{ stars: 3 }, { stars: 2 }] };
    const sent = pack({ all: [day, { ...day, battles: [] }], today: day });
    expect(sent.packed.match(/2026-10-08/g)).toHaveLength(2);
    const opened = unpack(sent);
    expect(opened).toEqual({ all: [day, { ...day, battles: [] }], today: day });
    expect(opened.today).toBe(opened.all[0]);
  });

  it("leaves out unset fields and passes plain data through", () => {
    expect(unpack(pack({ rank: 1, clan: undefined }))).toStrictEqual({ rank: 1 });
    const plain = { rank: 1 };
    expect(unpack(plain)).toBe(plain);
  });

  it("packs a page the browser opens, not one a tab opened before asks for", () => {
    const board = { entries: [{ rank: 1 }, { rank: 2 }] };
    const site = "https://clashlens.example/leaderboards/tracked";
    expect(packForPage(new Request(`${site}?page=2`), board)).toEqual(pack(board));
    expect(packForPage(new Request(`${site}.data?page=2`), board)).toBe(board);
  });

  it("carries a whole player page, writing each field name far fewer times", () => {
    const player = worstCasePlayer("#2PP", NOW);
    const json = JSON.stringify(player);
    const sent = sendPlayer(player);
    expect(JSON.parse(JSON.stringify(openPlayer(sent)))).toEqual(JSON.parse(json));
    expect(JSON.stringify(sent).length).toBeLessThan(json.length * 0.6);
  });
});
