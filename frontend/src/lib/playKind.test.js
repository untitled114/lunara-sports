import { describe, it, expect } from 'vitest'
import BOS_SA from '@/test/fixtures/plays-401910052.json'
import LAL_MEM from '@/test/fixtures/plays-401910051.json'
import REBOUNDS from '@/test/fixtures/plays-rebounds-20261201.json'
import { playKind, rebound, KIND_WORD } from './playKind'

const PLAYS = [...BOS_SA.data, ...LAL_MEM.data]
const find = (text) => PLAYS.find((p) => p.description.includes(text))

describe('playKind: what a play is, on every play of two real games', () => {
  it('names a made shot or free throw "made", a miss "miss"', () => {
    expect(playKind(find('Victor Wembanyama makes driving layup'))).toBe('made')
    expect(playKind(find('makes free throw 1 of 2'))).toBe('made')
    expect(playKind(find('misses free throw 1 of 2'))).toBe('miss')
    expect(playKind(find('misses 25-foot three point'))).toBe('miss')
  })

  it('calls a turnover a turnover even when the text says who stole it', () => {
    const p = find('bad pass')
    expect(p.description).toMatch(/turnover/)
    expect(playKind(find('steals)'))).toBe('turnover')
  })

  it('names fouls, substitutions, rebounds, timeouts and blocks', () => {
    expect(playKind(find('personal foul'))).toBe('foul')
    expect(playKind(find('enters the game for'))).toBe('sub')
    expect(playKind(find('defensive rebound'))).toBe('rebound')
    expect(playKind(find('timeout'))).toBe('timeout')
    expect(playKind(PLAYS.find((p) => p.event_type !== 'turnover' && /blocks/.test(p.description)))).toBe('block')
  })

  it('every scoring play of both games is made, and no other is', () => {
    expect(PLAYS.filter((p) => p.scoring_play).every((p) => playKind(p) === 'made')).toBe(true)
    expect(PLAYS.filter((p) => !p.scoring_play).some((p) => playKind(p) === 'made')).toBe(false)
  })

  it('every kind that gets one line has a word, and only those do', () => {
    const kinds = new Set(PLAYS.map(playKind))
    for (const k of kinds) expect(Boolean(KIND_WORD[k])).toBe(['miss', 'foul', 'turnover', 'block', 'steal', 'rebound'].includes(k))
  })

  it('a rebound says which kind and whose, on every rebound of both games', () => {
    const rebounds = PLAYS.filter((p) => playKind(p) === 'rebound')
    expect(rebounds.length).toBeGreaterThan(150)
    for (const p of rebounds) {
      const { text, by } = rebound(p)
      const side = /offensive/.test(p.description) ? 'Offensive' : 'Defensive'
      expect(text).toBe(/team rebound/.test(p.description) ? `${side}, team` : side)
      expect(by).toBe(/team rebound/.test(p.description) ? null : p.player_name)
    }
  })

  it('a team is never a player, and a player without a stored name keeps theirs', () => {
    const [team, player] = REBOUNDS.data
    expect(team.player_name).toBe('Trail Blazers')
    expect(rebound(team)).toEqual({ text: 'Offensive, team', by: null })
    expect(player.player_name).toBeNull()
    expect(rebound(player)).toEqual({ text: expect.stringMatching(/^(Off|Def)ensive$/), by: 'Tristan da Silva' })
  })
})
