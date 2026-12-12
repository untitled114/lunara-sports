// What a play is, from ESPN's own text and event type: the feed shows a basket large and
// everything else in one labeled line.
const MADE = /\bmakes\b/i
const MISS = /\bmisses\b/i
const TURNOVER = /turnover|traveling|lost ball|bad pass|steps out of bounds/i

export function playKind(play) {
  const d = play.description ?? ''
  if (/enters the game/i.test(d)) return 'sub'
  if (/timeout/i.test(d) && !/shot clock/i.test(d)) return 'timeout'
  if (MADE.test(d) || play.scoring_play) return 'made'
  if (MISS.test(d)) return 'miss'
  if (/rebound/i.test(d)) return 'rebound'
  if (TURNOVER.test(d)) return 'turnover'
  if (/blocks?\b/i.test(d)) return 'block'
  if (/steal/i.test(d)) return 'steal'
  if (/foul/i.test(d)) return 'foul'
  return 'other'
}

// The word on a one-line play. Baskets, substitutions and timeouts have their own row.
export const KIND_WORD = {
  miss: 'Missed',
  foul: 'Foul',
  turnover: 'Turnover',
  block: 'Block',
  steal: 'Steal',
  rebound: 'Rebound',
}

// What a rebound's line says next to its word: which kind, and whose (a team's is nobody's). The
// name is ESPN's text: a team's name may be stored as a player's, and a player's may be missing.
export function rebound(play) {
  const [, who, side, team] = (play.description ?? '').match(/^(.*?)\s*(offensive|defensive)\s+(team\s+)?rebound/i) ?? []
  if (!side) return { text: '', by: play.player_name ?? null }
  const kind = side[0].toUpperCase() + side.slice(1).toLowerCase()
  return team ? { text: `${kind}, team`, by: null } : { text: kind, by: who || null }
}
