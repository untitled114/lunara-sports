import { describe, it, expect } from 'vitest'
import MIA_PHI from '@/test/fixtures/plays-401909317.json'
import BOX from '@/test/fixtures/boxscore-401909317.json'
import BOS_SA from '@/test/fixtures/plays-401910052.json'
import LAL_MEM from '@/test/fixtures/plays-401910051.json'
import LAL_MEM_BOX from '@/test/fixtures/boxscore-401910051.json'
import REBOUNDS from '@/test/fixtures/plays-rebounds-20261201.json'
import { runningStats, countText } from './playStats'
import { oldestFirst } from './playOrder'
import { playKind } from './playKind'

// MIA @ PHI, 2026-11-24: every play and ESPN's final box score of the same game.
const PLAYS = [...MIA_PHI.data].sort(oldestFirst)
const players = [...BOX.data.home.players, ...BOX.data.away.players].filter((p) => !p.did_not_play)

describe('runningStats', () => {
  const stats = runningStats(PLAYS)
  const final = stats.get(PLAYS.at(-1).id)

  it.each([
    ['reb', 'rebounds'],
    ['to', 'turnovers'],
    ['pf', 'fouls'],
    ['stl', 'steals'],
    ['blk', 'blocks'],
    ['pts', 'points'],
  ])('after the last play, %s is ESPN\'s box score for every player', (mine, espn) => {
    expect(players.length).toBe(20)
    for (const p of players) expect(final[p.name]?.[mine] ?? 0, p.name).toBe(p[espn])
  })

  it('field goals and free throws made and taken are the box score\'s', () => {
    for (const p of players) {
      const s = final[p.name] ?? { fgm: 0, fga: 0, ftm: 0, fta: 0 }
      expect(`${s.fgm}-${s.fga}`, p.name).toBe(p.fg)
      expect(`${s.ftm}-${s.fta}`, p.name).toBe(p.ft)
    }
  })

  it('an offensive foul ESPN lists only as a turnover is a foul; one listed twice counts once', () => {
    const giannis = PLAYS.filter((p) => p.description.startsWith('Giannis Antetokounmpo') && /foul/.test(p.description))
    expect(giannis.map((p) => p.description)).toContain('Giannis Antetokounmpo offensive foul turnover')
    expect(final['Giannis Antetokounmpo'].pf).toBe(3)
  })

  it('a count is the total at that play, and never goes down', () => {
    const name = 'Giannis Antetokounmpo'
    let before = 0
    for (const play of PLAYS) {
      const now = stats.get(play.id)[name]?.reb ?? 0
      expect(now - before).toBe(/^Giannis Antetokounmpo (offensive|defensive) rebound$/.test(play.description) ? 1 : 0)
      before = now
    }
  })

  it('points are ESPN\'s own for a play, not its words', () => {
    const play = PLAYS.find((p) => p.description.startsWith('LeBron James makes 26-foot running jump shot'))
    expect(play.score_value).toBe(3)
    const before = stats.get(PLAYS[PLAYS.indexOf(play) - 1].id)['LeBron James'].pts
    expect(stats.get(play.id)['LeBron James'].pts - before).toBe(3)
  })

  it('a heave at the buzzer is not a shot taken, as in ESPN\'s box score', () => {
    const play = PLAYS.find((p) => p.description === 'Tyrese Maxey misses heave jump shot')
    const before = stats.get(PLAYS[PLAYS.indexOf(play) - 1].id)['Tyrese Maxey'].fga
    expect(stats.get(play.id)['Tyrese Maxey'].fga).toBe(before)
  })

  it('a blocked shot is its shooter\'s attempt', () => {
    const play = PLAYS.find((p) => /blocks Jaylen Brown/.test(p.description))
    const before = stats.get(PLAYS[PLAYS.indexOf(play) - 1].id)['Jaylen Brown'].fga
    expect(stats.get(play.id)['Jaylen Brown'].fga - before).toBe(1)
  })

  it('a team rebound is no player\'s', () => {
    const team = PLAYS.find((p) => /team rebound/.test(p.description))
    expect(Object.keys(stats.get(team.id))).not.toContain(team.description.split(' ')[0])
  })
})

describe('runningStats on another real game (LAL @ MEM, 2026-11-29)', () => {
  const plays = [...LAL_MEM.data].sort(oldestFirst)
  const final = runningStats(plays).get(plays.at(-1).id)

  it('an offensive foul ESPN lists both as a foul and as a turnover counts once', () => {
    const lovering = plays.filter((p) => p.description.startsWith('Lawson Lovering') && /offensive foul/.test(p.description))
    expect(lovering.map((p) => p.description)).toEqual(expect.arrayContaining(['Lawson Lovering offensive foul', 'Lawson Lovering offensive foul turnover']))
    const box = [...LAL_MEM_BOX.data.home.players, ...LAL_MEM_BOX.data.away.players].find((p) => p.name === 'Lawson Lovering')
    expect(final['Lawson Lovering'].pf).toBe(box.fouls)
  })

  it('points equal the box score for every player but one, where ESPN disagrees with itself', () => {
    const box = [...LAL_MEM_BOX.data.home.players, ...LAL_MEM_BOX.data.away.players].filter((p) => !p.did_not_play)
    // ESPN's play list has one more two-point basket of Austin Reaves (6 made) than its box score
    // (5-13, 27 points); nothing in the list says why.
    const reaves = box.find((p) => p.name === 'Austin Reaves')
    expect([reaves.fg, reaves.points, final['Austin Reaves'].fgm, final['Austin Reaves'].pts]).toEqual(['5-13', 27, 6, 29])
    for (const p of box.filter((x) => x !== reaves)) expect(final[p.name]?.pts ?? 0, p.name).toBe(p.points)
  })
})

describe('a team stored as a player', () => {
  it('has no rebounds', () => {
    const [team] = REBOUNDS.data
    expect(team.player_name).toBe('Trail Blazers')
    expect(runningStats([team]).get(team.id)['Trail Blazers']?.reb ?? 0).toBe(0)
  })
})

describe('countText: what a line shows above its clock', () => {
  const ORDERED = [...BOS_SA.data].sort(oldestFirst)
  const stats = runningStats(ORDERED)
  const line = (text) => {
    const play = ORDERED.find((p) => p.description.startsWith(text))
    return countText(playKind(play), play, play.player_name, stats.get(play.id))
  }

  it('says the right thing for each kind of line', () => {
    expect(line('Derrick White defensive rebound')).toMatch(/^\d+ reb$/)
    expect(line('Hugo Gonzalez personal foul')).toMatch(/^\d+ PF$/)
    expect(line('Payton Pritchard misses 25-foot three')).toMatch(/^\d+-\d+ FG$/)
    expect(line('Victor Wembanyama misses free throw 1 of 2')).toMatch(/^\d+-\d+ FT$/)
    const turnover = ORDERED.find((p) => playKind(p) === 'turnover' && p.player_name)
    expect(countText('turnover', turnover, turnover.player_name, stats.get(turnover.id))).toMatch(/^\d+ TO$/)
    const block = ORDERED.find((p) => playKind(p) === 'block' && p.player_name)
    expect(countText('block', block, block.player_name, stats.get(block.id))).toMatch(/^\d+ blk$/)
  })

  it('a line without a player says nothing', () => {
    const team = ORDERED.find((p) => /team rebound/.test(p.description))
    expect(countText('rebound', team, null, stats.get(team.id))).toBeNull()
  })
})
