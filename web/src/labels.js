// What the labels on Columbia's floor plans mean: room types and floor names.
// Shared by the page and server/agent.js, so both describe a room the same way.

export const TYPE_NAME = {
  SNGL: 'Single', SNG: 'Single', SGL: 'Single', DBL: 'Double', TRPL: 'Triple', QUAD: 'Quad',
  WTD: 'Walk-through double',
  // apartment halls (Watt, Woodbridge)
  BR: 'Bedroom', STUDIO: 'Studio', 'STUDIO DBL': 'Studio double', '1BR DBL': 'One-bedroom double',
  '2BR': 'Two-bedroom',
};

/** "DBL" -> "Double". A type the list above doesn't know is shown as the plan prints it. */
export const typeName = (type) => TYPE_NAME[type] || type || '';

const SURE = { SNGL: 1, SNG: 1, SGL: 1, DBL: 2, TRPL: 3, QUAD: 4 };
/** Residents, where the type says so outright; null for the rest. */
export const residents = (type) => SURE[type] ?? null;

/** How many beds and desks a room starts with. A guess for types that don't say. */
export function occupants(type, sf = 0) {
  if (SURE[type]) return SURE[type];
  const t = String(type || '').toUpperCase();
  // A walk-through double is two rooms; most plans label each one, some label the pair.
  if (t === 'WTD') return sf >= 200 ? 2 : 1;
  return /DBL|DOUBLE/.test(t) ? 2 : 1;
}

const TOWNHOUSE = { L: 'Lower', M: 'Middle', U: 'Upper' }; // East Campus sheets LT1, MT3, UT4 ...
const townhouse = (label) => /^([LMU])T(\d)$/.exec(label);

/** Floor as it reads in a list: "07" -> "7", "M" -> "Mezzanine", "LT1" -> "Lower townhouse 1". */
export function floorShort(label) {
  const s = String(label ?? '');
  if (/^\d+$/.test(s)) return String(+s);
  if (s === 'M') return 'Mezzanine';
  const t = townhouse(s);
  return t ? `${TOWNHOUSE[t[1]]} townhouse ${t[2]}` : s;
}

/** Floor as it reads in a heading: "Floor 7", "Mezzanine", "Lower townhouse, level 1". */
export function floorTitle(label) {
  const s = String(label ?? '');
  if (s === 'M') return 'Mezzanine';
  const t = townhouse(s);
  if (t) return `${TOWNHOUSE[t[1]]} townhouse, level ${t[2]}`;
  return `Floor ${floorShort(s)}`;
}
