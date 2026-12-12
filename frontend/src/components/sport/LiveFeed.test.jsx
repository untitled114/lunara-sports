import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, within, fireEvent, act } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { LiveFeed } from './LiveFeed'
import { TEAM_COLORS, feedWash } from '@/utils/teamColors'
import BOS_SA from '@/test/fixtures/plays-401910052.json'
import ORL_BOX from '@/test/fixtures/boxscore-401909297-final.json' // ORL @ MIL
import REBOUNDS from '@/test/fixtures/plays-rebounds-20261201.json'
import FEED from '@/test/fixtures/feed-401910065.json'
import BOX from '@/test/fixtures/boxscore-401909317.json'
import MIA_PHI from '@/test/fixtures/plays-401909317.json'

// Real BOS @ SA plays (2026-11-29), newest first, as the feed gets them. The box score is a
// real one too; it only supplies headshots and links by player name.
vi.mock('@/context/ThemeContext', () => ({ useTheme: () => ({ refreshInterval: 2 }) }))

const ids = Object.fromEntries([...BOX.data.home.players, ...BOX.data.away.players].map((p) => [p.name, true]))
const ORDERED = [...BOS_SA.data].sort((a, b) => b.espn_order - a.espn_order)
const at = (text) => ORDERED.find((p) => p.description.includes(text))
const NEWEST = (from, n) => {
  const i = ORDERED.findIndex((p) => p.id === from.id)
  return ORDERED.slice(i, i + n)
}

function feed(plays, props = {}) {
  return (
    <MemoryRouter>
      <LiveFeed gameId="401910052" status="live" homeTeam="SA" awayTeam="BOS" plays={plays} connected boxData={BOX.data} {...props} />
    </MemoryRouter>
  )
}
const rows = () => screen.getAllByTestId(/^feed-(made|line|quiet)$/)

describe('the feed rows', () => {
  const segment = () => {
    const i = ORDERED.findIndex((p) => p.description.startsWith('Neemias Queta makes 7-foot'))
    const j = ORDERED.findIndex((p) => p.description.startsWith('Victor Wembanyama misses free throw 1 of 2'))
    return ORDERED.slice(j, i + 1)
  }

  it('a basket sits on its team color: bold title, player, assist, then score and clock, and no points number', () => {
    const three = at('Victor Wembanyama makes 24-foot three point jumper')
    render(feed(NEWEST(three, 3)))
    const row = screen.getByTestId('feed-made')
    expect(row).toHaveClass('feed-wash')
    expect(row.style.getPropertyValue('--wash')).toBe(TEAM_COLORS.SA.primary)
    expect(within(row).queryByText(/\+3/)).toBeNull()
    expect(within(row).getByText('24\' three').style.fontWeight).toBe('600')
    expect(within(row).getByText('V. Wembanyama')).toBeInTheDocument()
    expect(within(row).getByText('K. Johnson')).toBeInTheDocument()
    expect(within(row).getByText(`${three.away_score}-${three.home_score}`)).toBeInTheDocument()
    expect(within(row).getByText(`Q2 ${three.clock}`)).toBeInTheDocument()
  })

  it('no row of a whole game says how many points a basket was worth, or has a fire button', () => {
    render(feed(ORDERED))
    expect(screen.queryByText(/^\+\d$/)).toBeNull()
    expect(screen.queryByRole('button', { name: /fire/i })).toBeNull()
  })

  it('a wash is the team of the player who scored', () => {
    const made = ORDERED.filter((p) => p.scoring_play)
    render(feed(ORDERED))
    const washes = screen.getAllByTestId('feed-made').map((r) => r.style.getPropertyValue('--wash'))
    expect(washes).toEqual(made.map((p) => feedWash(p.team)['--wash']))
    expect(new Set(washes).size).toBe(2)
  })

  it('a miss, a foul and a turnover have their label first, then photo and name, then the clock', () => {
    const miss = at('Payton Pritchard misses 25-foot three point')
    render(feed([miss]))
    const line = screen.getByTestId('feed-line').firstElementChild
    expect(line.firstElementChild).toHaveTextContent('Missed')
    expect(line.lastElementChild).toHaveTextContent(`Q2 ${miss.clock}`)
    expect(within(line).getByText(/P. Pritchard/).closest('.whitespace-nowrap')).not.toBeNull() // a name is never split
  })

  it('a rebound is a labeled line like the others: label, photo, kind and name, clock', () => {
    const reb = ORDERED.find((p) => /defensive rebound$/.test(p.description) && p.player_name && !/team/.test(p.description))
    render(feed([reb]))
    const line = screen.getByTestId('feed-line').firstElementChild
    expect(line.firstElementChild).toHaveTextContent(/^Rebound$/)
    expect(line.firstElementChild).toHaveClass('feed-label', 'feed-label-rebound')
    expect(line).toHaveTextContent(`Defensive ${reb.player_name[0]}. ${reb.player_name.split(' ').slice(1).join(' ')}`)
    expect(line.lastElementChild).toHaveTextContent(`Q${reb.quarter} ${reb.clock}`)
  })

  it('a line shows its player\'s total of that kind at that moment above the clock', () => {
    const reb = ORDERED.find((p) => p.description === 'Derrick White defensive rebound')
    const then = ORDERED.filter((p) => p.espn_order <= reb.espn_order)
    const total = then.filter((p) => /^Derrick White (offensive|defensive) rebound$/.test(p.description)).length
    render(feed(ORDERED))
    const line = screen.getAllByTestId('feed-line').find((r) => r.textContent.includes('Defensive D. White') && r.textContent.includes(`Q${reb.quarter} ${reb.clock}`))
    const right = line.firstElementChild.lastElementChild
    expect(right.firstElementChild).toHaveTextContent(new RegExp(`^${total} reb$`))
    expect(right.lastElementChild).toHaveTextContent(`Q${reb.quarter} ${reb.clock}`)
  })

  it('a basket\'s points are ESPN\'s own, even when its words say less', () => {
    const plays = [...MIA_PHI.data].sort((a, b) => b.espn_order - a.espn_order)
    const shot = plays.find((p) => p.description.startsWith('LeBron James makes 26-foot running jump shot'))
    const total = plays.filter((p) => p.player_name === 'LeBron James' && p.scoring_play && p.espn_order <= shot.espn_order).reduce((n, p) => n + p.score_value, 0)
    render(feed(plays, { plays, boxData: BOX.data }))
    const row = screen.getAllByTestId('feed-made').find((r) => r.textContent.includes(`Q${shot.quarter} ${shot.clock}`) && r.textContent.includes('L. James'))
    expect(row).toHaveTextContent(`L. James · ${total} pt`)
  })

  it('a team rebound names no player and shows the team logo', () => {
    render(feed([REBOUNDS.data[0]]))
    const line = screen.getByTestId('feed-line')
    expect(line).toHaveTextContent('Offensive, team')
    expect(line.firstElementChild.lastElementChild.children).toHaveLength(1) // the clock alone
    expect(line).not.toHaveTextContent('Blazers')
    expect(line.querySelector('img').src).toContain('por')
  })

  it('a rebounder without a stored name is still named', () => {
    render(feed([REBOUNDS.data[1]], { boxData: ORL_BOX.data }))
    const line = screen.getByTestId('feed-line')
    expect(line).toHaveTextContent('T. da Silva')
    expect(line.querySelector('img').src).toContain('headshots')
    expect(within(line).getByRole('link', { name: 'T. da Silva' })).toBeInTheDocument()
  })

  it('every labeled line of a whole game has its kind of label; plain lines are substitutions and the like', () => {
    render(feed(ORDERED))
    const label = { Missed: 'miss', Foul: 'foul', Turnover: 'turnover', Block: 'block', Steal: 'steal', Rebound: 'rebound' }
    for (const line of screen.getAllByTestId('feed-line')) {
      const chip = line.firstElementChild.firstElementChild
      expect(chip).toHaveClass('feed-label', `feed-label-${label[chip.textContent]}`)
    }
    for (const line of screen.getAllByTestId('feed-quiet')) {
      expect(line.textContent).not.toMatch(/rebound|misses|foul|turnover|blocks|steals/i)
    }
  })

  it('one substitution is one line; several of one team at one moment are one line', () => {
    render(feed(segment()))
    const lines = screen.getAllByTestId('feed-quiet').map((r) => r.textContent)
    expect(lines.filter((l) => /substitutions/.test(l))).toEqual([
      '2 substitutions: Sam Hauser, Luka Garza in',
    ])
    expect(lines).toContain('Dylan Harper in for Keldon Johnson')
    expect(lines.join('\n')).not.toMatch(/enters the game/)
  })

  it('a line of several substitutions of one team names the players who came in, with its team logo', () => {
    render(feed(segment()))
    const merged = screen.getAllByTestId('feed-quiet').find((r) => /2 substitutions/.test(r.textContent))
    expect(merged.querySelector('img').src).toContain('bos')
  })

  it('names are links: plain on a line of their own, with a dotted underline inside a sentence', () => {
    const made = MIA_PHI.data.find((p) => p.scoring_play && ids[p.player_name] && !/assist/.test(p.description))
    const foul = MIA_PHI.data.find((p) => /foul/.test(p.event_type) && ids[p.player_name])
    render(feed([made, foul], { plays: [made, foul], boxData: BOX.data }))
    const [basket, line] = [screen.getByTestId('feed-made'), screen.getByTestId('feed-line')].map((r) => within(r).getByRole('link'))
    expect(basket.className).not.toMatch(/underline/)
    expect(line).toHaveClass('decoration-dotted')
    expect(line).toHaveAttribute('href', expect.stringContaining('/player/'))
  })

  it('every play of a whole real game is drawn, substitutions counted in their lines', () => {
    render(feed(ORDERED))
    const count = (line) => Number(line.match(/^(\d+) substitutions/)?.[1] ?? 1)
    const drawn = rows().reduce((n, r) => n + (r.dataset.testid === 'feed-quiet' ? count(r.textContent) : 1), 0)
    expect(drawn + screen.getAllByText('Timeout').length).toBe(ORDERED.length)
  })
})

describe('new plays', () => {
  const START = 100
  const before = ORDERED.slice(START)
  const after = ORDERED.slice(START - 3)
  let now

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] })
    now = new Date('2026-11-30T21:00:00Z')
    vi.setSystemTime(now)
  })
  afterEach(() => vi.useRealTimers())
  const list = () => screen.getByTestId('feed-list')
  const scrolled = (y) => {
    Object.defineProperty(list(), 'scrollTop', { value: y, writable: true, configurable: true })
    fireEvent.scroll(list())
  }

  it('nothing glows on arrival of the page, and the newest play glows for four seconds when one comes', () => {
    const { rerender } = render(feed(before))
    expect(document.querySelector('.feed-new')).toBeNull()
    rerender(feed(after))
    const glowing = document.querySelectorAll('.feed-new')
    expect(glowing).toHaveLength(1)
    expect(rows()[0]).toBe(glowing[0])
    act(() => vi.advanceTimersByTime(3_900))
    expect(document.querySelector('.feed-new')).not.toBeNull()
    act(() => vi.advanceTimersByTime(200))
    expect(document.querySelector('.feed-new')).toBeNull()
  })

  it('stays where the reader is, and offers the new plays', () => {
    const { rerender } = render(feed(before))
    scrolled(300)
    rerender(feed(after))
    expect(list().scrollTop).toBe(300)
    const button = screen.getByRole('button', { name: '3 new plays' })
    fireEvent.click(button)
    expect(list().scrollTop).toBe(0)
    expect(screen.queryByRole('button', { name: /new plays?$/ })).toBeNull()
  })

  it('adds up across arrivals, and goes when the reader scrolls back up', () => {
    const { rerender } = render(feed(before))
    scrolled(300)
    rerender(feed(after))
    rerender(feed(ORDERED.slice(START - 4)))
    expect(screen.getByRole('button', { name: '4 new plays' })).toBeInTheDocument()
    scrolled(0)
    expect(screen.queryByRole('button', { name: /new plays?$/ })).toBeNull()
  })

  it('at the top the list follows and offers nothing', () => {
    const { rerender } = render(feed(before))
    rerender(feed(after))
    expect(list().scrollTop).toBe(0)
    expect(screen.queryByRole('button', { name: /new plays?$/ })).toBeNull()
  })

  it('a one-play arrival is named in the singular', () => {
    const { rerender } = render(feed(before))
    scrolled(300)
    rerender(feed(ORDERED.slice(START - 1)))
    expect(screen.getByRole('button', { name: '1 new play' })).toBeInTheDocument()
  })

  it('tells screen readers how many came, politely, and nothing on load', () => {
    const { rerender } = render(feed(before))
    expect(screen.getByTestId('feed-announce')).toHaveTextContent('')
    rerender(feed(after))
    expect(screen.getByTestId('feed-announce')).toHaveAttribute('aria-live', 'polite')
    expect(screen.getByTestId('feed-announce')).toHaveTextContent('3 new plays')
  })

  it('a play added lower down, filled in late, is not called new', () => {
    const { rerender } = render(feed([...before.slice(0, 10), ...before.slice(12)]))
    rerender(feed(before))
    expect(document.querySelector('.feed-new')).toBeNull()
  })
})

describe('last play time', () => {
  beforeEach(() => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] }))
  afterEach(() => vi.useRealTimers())

  it('counts seconds, then minutes, from when the last play came', () => {
    vi.setSystemTime(new Date('2026-11-30T21:00:00Z'))
    const plays = ORDERED.slice(100)
    const { rerender } = render(feed(plays))
    rerender(feed(ORDERED.slice(97)))
    expect(screen.getByText('Last play 0s ago')).toBeInTheDocument()
    act(() => vi.advanceTimersByTime(6_000))
    expect(screen.getByText('Last play 6s ago')).toBeInTheDocument()
    act(() => vi.advanceTimersByTime(60_000))
    expect(screen.getByText('Last play 1m ago')).toBeInTheDocument()
  })

  it('on load it is the newest play stored time, never negative', () => {
    const plays = ORDERED.slice(100)
    vi.setSystemTime(new Date(new Date(plays[0].created_at).getTime() + 12_000))
    const { unmount } = render(feed(plays))
    expect(screen.getByText('Last play 12s ago')).toBeInTheDocument()
    unmount()
    vi.setSystemTime(new Date(new Date(plays[0].created_at).getTime() - 5_000))
    render(feed(plays))
    expect(screen.getByText('Last play 0s ago')).toBeInTheDocument()
  })

  it('is not shown for a game that is not being played', () => {
    render(feed(ORDERED.slice(100), { status: 'final' }))
    expect(screen.queryByText(/Last play/)).toBeNull()
  })
})

describe('corrections and take-backs (BOS @ DAL, as the API sent them)', () => {
  const at = (n) => {
    const rows = new Map(FEED.history.map((p) => [p.id, p]))
    for (const { type, data } of FEED.messages.slice(0, n)) {
      if (type === 'play') rows.set(data.id, data)
      else if (type === 'play_update') data.forEach((p) => rows.set(p.id, p))
      else data.ids.forEach((id) => rows.delete(id))
    }
    return [...rows.values()].sort((a, b) => b.espn_order - a.espn_order)
  }
  const game = (plays) => (
    <LiveFeed gameId="401910065" status="live" homeTeam="DAL" awayTeam="BOS" plays={plays} connected />
  )
  const messageAfter = (text) =>
    FEED.messages.findIndex((m) => m.type === 'play_update' && m.data.some((p) => p.description.startsWith(text)))

  it('the newest play corrected changes in place: no new glow, no count, nothing announced', () => {
    const n = messageAfter('Sam Hauser makes 23-foot shot')
    const { rerender } = render(game(at(n)))
    expect(within(rows()[0]).queryByText('S. Hauser')).toBeNull()
    rerender(game(at(n + 1)))
    expect(within(rows()[0]).getByText('S. Hauser')).toBeInTheDocument()
    expect(within(rows()[0]).getByText('H. Gonzalez')).toBeInTheDocument()
    expect(document.querySelector('.feed-new')).toBeNull()
    expect(screen.queryByRole('button', { name: /new plays?$/ })).toBeNull()
    expect(screen.getByTestId('feed-announce')).toHaveTextContent('')
  })

  it('a play taken back leaves, without a glow, a count or an announcement', () => {
    const n = FEED.messages.findIndex((m) => m.type === 'play_removed')
    // "Mitchell Robinson misses tip shot"
    const taken = () => rows().filter((r) => /M\. Robinson.*Q3 7:03/.test(r.textContent))
    const { rerender } = render(game(at(n)))
    expect(taken()).toHaveLength(1)
    rerender(game(at(n + 1)))
    expect(taken()).toHaveLength(0)
    expect(document.querySelector('.feed-new')).toBeNull()
    expect(screen.getByTestId('feed-announce')).toHaveTextContent('')
  })

  it('a play taken back does not make the next new one look like many', () => {
    const n = FEED.messages.findIndex((m) => m.type === 'play_removed')
    const m = FEED.messages.findIndex((x, i) => i > n && x.type === 'play')
    const { rerender } = render(game(at(n)))
    rerender(game(at(n + 1)))
    rerender(game(at(m + 1)))
    expect(screen.getByTestId('feed-announce')).toHaveTextContent('1 new play')
  })
})
