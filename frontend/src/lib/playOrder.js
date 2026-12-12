// A play's place in the game's time order. ESPN renumbers plays mid-game, so the stored
// sequence number is not a time order; plays written since the API stores ESPN's list
// position carry it as `espn_order`. Older rows fall back to the sequence number.
export function playTime(play) {
  return play.espn_order ?? play.sequence_number;
}

export const oldestFirst = (a, b) => playTime(a) - playTime(b);
export const newestFirst = (a, b) => playTime(b) - playTime(a);

// When a copy of a play was made. (An API that does not say: every copy is the newest.)
const stamp = (play) => Date.parse(play.updated_at) || 0;
const isOlder = (copy, have) => stamp(copy) > 0 && stamp(copy) < stamp(have);

// One entry per play row (its id): a corrected or renumbered play replaces its old copy, an old
// copy arriving late does not, and a play that took over another's number never hides it.
// Newest first.
export function mergePlays(prev, incoming) {
  const byId = new Map(prev.map((p) => [p.id, p]));
  for (const p of incoming) {
    const have = byId.get(p.id);
    if (!have || !isOlder(p, have)) byId.set(p.id, p);
  }
  return [...byId.values()].sort(newestFirst);
}

// The plays after joining (again): a play inside the history's span that it does not have was
// taken back, unless it was stored after the history was read (row ids only grow).
export function mergeHistory(prev, history) {
  if (!history.length) return prev;
  const ids = new Set(history.map((p) => p.id));
  const last = Math.max(...ids);
  const from = Math.min(...history.map(playTime));
  return mergePlays(prev.filter((p) => ids.has(p.id) || p.id > last || playTime(p) < from), history);
}

export const samePlays = (a, b) =>
  a.length === b.length && a.every((p, i) => p.id === b[i].id && stamp(p) === stamp(b[i]));
