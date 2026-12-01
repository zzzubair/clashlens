import { readArmy, type ArmyUnit, type ArmyUnitNames } from "../lib/army";
import "./army-art.css";

// Official unit art from the Supercell Fan Kit, used under the Fan Content
// Policy the footer links to. Each file is named after the unit's saved id,
// "troop:23" as troop-23.webp.
const ART = import.meta.glob<string>("../units/*.webp", {
  eager: true,
  query: "?no-inline",
  import: "default",
});
const art = (id: string) => ART[`../units/${id.replace(":", "-")}.webp`];

// The troops each army type is named after (python/src/clashlens/army_types.py).
const TYPE_TROOPS: Record<string, string> = {
  "3": "troop:132",
  "4": "troop:8,troop:65",
  "5": "troop:80",
  "6": "troop:84,troop:57",
  "7": "troop:147",
  "8": "troop:65",
  "9": "troop:5,troop:17",
  "10": "troop:109",
  "11": "troop:27,troop:109",
  "12": "troop:57",
  "13": "troop:110",
  "14": "troop:8",
  "15": "troop:66",
  "16": "troop:132,troop:109",
};

/** The art for a row's key ("troop:23", "hero:1|equipment:15", "army-type:3"), at most three. */
export function unitArt(unitKey: string): string[] {
  const type = /^army-type:(\d+)$/.exec(unitKey)?.[1];
  return (type === undefined ? unitKey : (TYPE_TROOPS[type] ?? ""))
    .replace(/@\d+$/, "")
    .replace(/^cc:/, "")
    .split(/[|,]/)
    .flatMap((id) => art(id) ?? [])
    .slice(0, 3);
}

/** A list row's unit art from its key; decorative. */
export function RowArt({ unitKey }: { unitKey: string }) {
  const srcs = unitArt(unitKey);
  return (
    <span className="row-art" aria-hidden="true">
      {srcs.map((src, i) => (
        <img
          key={i}
          src={src}
          alt=""
          width={36}
          height={36}
          loading="lazy"
          decoding="async"
        />
      ))}
    </span>
  );
}

function Unit({
  id,
  count,
  names,
  small,
}: {
  id: string;
  count?: number;
  names: ArmyUnitNames;
  small?: boolean;
}) {
  const name = names[id]?.name ?? id;
  const label = count === undefined ? name : `${count} × ${name}`;
  const src = art(id);
  return (
    <span className={`unit${small ? " small" : ""}`} title={label}>
      {src ? (
        <img
          src={src}
          alt={label}
          width={44}
          height={44}
          loading="lazy"
          decoding="async"
        />
      ) : (
        <span className="unit-name">{name}</span>
      )}
      {count !== undefined && count > 1 ? (
        <span className="unit-count" aria-hidden="true">
          {count}
        </span>
      ) : null}
    </span>
  );
}

const units = (list: ArmyUnit[], names: ArmyUnitNames) =>
  list.map((u, i) => (
    <Unit key={`${u.id}-${i}`} id={u.id} count={u.count} names={names} />
  ));

/** The army a Copy army code holds, drawn as unit art. */
export function ArmyDrawing({ code, names }: { code: string; names: ArmyUnitNames }) {
  const army = readArmy(code, names);
  if (army === null) return null;
  const castle = [
    ...army.clanCastle.troops,
    ...army.clanCastle.siege,
    ...army.clanCastle.spells,
  ];
  return (
    <div className="army" role="group" aria-label="Army">
      <div className="army-line">
        {units([...army.troops, ...army.siege, ...army.spells], names)}
      </div>
      {castle.length ? (
        <div className="army-line">
          <span className="t-label army-cc">Clan Castle</span>
          {units(castle, names)}
        </div>
      ) : null}
      {army.heroes.length ? (
        <div className="army-line">
          {army.heroes.map((hero) => (
            <span className="army-hero" key={hero.id}>
              <Unit id={hero.id} names={names} />
              {hero.equipment.map((id) => (
                <Unit key={id} id={id} names={names} small />
              ))}
              {hero.pet ? <Unit id={hero.pet} names={names} small /> : null}
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
}
