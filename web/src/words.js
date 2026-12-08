// Plain-words helpers shared by the room page and the sunlight method page.

export const SCORE_NAME = { 5: 'High', 4: 'Medium', 3: 'Minimum', 2: 'Low', 1: 'None' };

export const DIR = {
  N: 'north', NNE: 'north-northeast', NE: 'northeast', ENE: 'east-northeast', E: 'east', ESE: 'east-southeast',
  SE: 'southeast', SSE: 'south-southeast', S: 'south', SSW: 'south-southwest', SW: 'southwest', WSW: 'west-southwest',
  W: 'west', WNW: 'west-northwest', NW: 'northwest', NNW: 'north-northwest',
};

/** 4.33 -> "4 h 20 min"; 0 -> "None". */
export const fmtH = (h, none = 'None') => {
  if (h == null) return '—';
  const m = Math.round(h * 60);
  if (!m) return none;
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ''}`;
};

/** ["a", "b", "c"] -> "a, b and c". */
export const list = (xs) => (xs.length < 2 ? xs.join('') : `${xs.slice(0, -1).join(', ')} and ${xs.at(-1)}`);

/** "W 114TH ST" -> "W 114th St". */
export const streetName = (t) => t.toLowerCase().replace(/\b([a-z])/g, (c) => c.toUpperCase()).replace(/\b(\d+)(St|Ave)\b/g, '$1 $2');

/** "Broadway Hall" -> "Broadway"; names without "Hall" stay as they are. */
export const shortName = (name) => name.replace(/ Hall$/, '');

/** Round a distance the way a person would say it: to 10 ft under 100 ft, to 50 ft beyond. */
export const roundFt = (ft) => (ft < 100 ? Math.max(10, Math.round(ft / 10) * 10) : Math.round(ft / 50) * 50);

export const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
