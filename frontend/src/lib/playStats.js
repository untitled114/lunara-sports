// Each player's running totals at every play, from ESPN's plays: what the feed shows next to a
// play. Over 17 real games (2026-11-29/30) they equal ESPN's box score for this share of players:
// points 99%, free throws 99%, fouls 99%, steals 98%, blocks 97%, turnovers 96%, field goals 95%,
// rebounds 91%. The rest are mostly one off, where ESPN's play list and its box score disagree.
import { oldestFirst } from './playOrder'
import { rebound } from './playKind'

const empty = () => ({ pts: 0, threes: 0, ast: 0, reb: 0, fgm: 0, fga: 0, ftm: 0, fta: 0, to: 0, pf: 0, blk: 0, stl: 0 })

// A foul of a player (not a technical, and not the turnover an offensive foul also is).
const isFoul = (d) => /\bfoul\b/i.test(d) && !/turnover|technical/i.test(d)
const at = (play) => `${play.player_name}|${play.quarter}|${play.clock}`

/** Map of play id -> { player name -> totals after that play }. */
export function runningStats(plays) {
  const ordered = [...plays].sort(oldestFirst)
  const byPlayer = (p) => p.player_name && (p.description ?? '').startsWith(p.player_name)
  // ESPN lists an offensive foul once as a foul and once as a turnover, or only as the turnover.
  const fouled = new Set(ordered.filter((p) => byPlayer(p) && isFoul(p.description)).map(at))
  const live = {}
  const of = (name) => (live[name] ??= empty())
  const out = new Map()

  for (const play of ordered) {
    const text = play.description ?? ''
    const d = text.toLowerCase()
    const name = play.player_name
    if (name) {
      const s = of(name)
      if (d.includes('makes')) {
        // ESPN's own points: its text may call a three a "running jump shot".
        const three = play.score_value === 3 || (play.score_value == null && /three point|3-point|3pt/.test(d))
        if (d.includes('free throw')) { s.ftm += 1; s.fta += 1 }
        else { s.fgm += 1; s.fga += 1; if (three) s.threes += 1 }
        s.pts += play.score_value ?? (d.includes('free throw') ? 1 : three ? 3 : 2)
      } else if (d.includes('misses')) {
        if (d.includes('free throw')) s.fta += 1
        else if (!d.includes('heave')) s.fga += 1 // ESPN's box score leaves a heave out
      }
    }
    if (byPlayer(play)) {
      const s = of(name)
      if (/turnover|traveling/.test(d)) s.to += 1
      if (isFoul(text) || (/offensive foul turnover/.test(d) && !fouled.has(at(play)))) s.pf += 1
      if (text.startsWith(`${name} blocks `)) s.blk += 1
    }
    const reb = rebound(play)
    if (reb.by && / (offensive|defensive) rebound$/.test(d)) of(reb.by).reb += 1
    // A blocked shot is listed only as the block: it is the shooter's attempt.
    const blocked = text.match(/^.+? blocks (.+?) ?'s /)
    if (blocked) of(blocked[1]).fga += 1
    const steal = text.match(/\(([^()]+?) steals\)/)
    if (steal) of(steal[1]).stl += 1
    const assist = text.match(/\(([^)]+)\s+assists?\)/i)
    if (assist) of(assist[1].trim()).ast += 1

    const snap = {}
    for (const k in live) snap[k] = { ...live[k] }
    out.set(play.id, snap)
  }
  return out
}

const COUNT = {
  rebound: (s) => `${s.reb} reb`,
  turnover: (s) => `${s.to} TO`,
  foul: (s) => `${s.pf} PF`,
  block: (s) => `${s.blk} blk`,
  steal: (s) => `${s.stl} stl`,
  miss: (s) => `${s.fgm}-${s.fga} FG`,
  missFreeThrow: (s) => `${s.ftm}-${s.fta} FT`,
}

/** What a one-line play shows above its clock: its player's total of that kind, or null. */
export function countText(kind, play, by, stats) {
  const s = by && stats ? stats[by] : null
  const k = kind === 'miss' && /free throw/i.test(play.description ?? '') ? 'missFreeThrow' : kind
  return s && COUNT[k] ? COUNT[k](s) : null
}
