import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
// Real plays of the two games people were moving between on 2026-11-29, when the BOS @ SA
// feed filled with LAL @ MEM plays and kept reconnecting. The page's status is a real
// record's own: SA @ POR captured while it was live, and games that were final.
import LAL_MEM from '@/test/fixtures/plays-401910051.json'
import BOS_SA from '@/test/fixtures/plays-401910052.json'
import gamesLive from '@/test/fixtures/games-20261125-live.json'
import boxScore from '@/test/fixtures/boxscore-401909317.json'
// One real game's box score at two moments: ORL @ MIL at the start of the 3rd (52-37) and
// final (107-99).
// BOS @ DAL: the API's messages, corrections and take-backs included.
import FEED from '@/test/fixtures/feed-401910065.json'
import BOX_LIVE from '@/test/fixtures/boxscore-401909297-live.json'
import BOX_FINAL from '@/test/fixtures/boxscore-401909297-final.json'

const api = vi.hoisted(() => ({ fetchPlays: vi.fn(), fetchBoxScore: vi.fn() }))
vi.mock('@/services/api', () => api)
vi.mock('@/context/ThemeContext', () => ({ useTheme: () => ({ refreshInterval: 2 }) }))

import { useGameFeed } from './useGameFeed'

const LIVE = gamesLive.data.find((g) => g.status === 'live')
const FINAL = gamesLive.data.find((g) => g.status === 'final')
const A = '401910051'
const B = '401910052'
const PLAYS = { [A]: LAL_MEM.data, [B]: BOS_SA.data }

// A stand-in for the browser WebSocket that closes as a browser's does: close() only starts
// closing, and onclose runs later, after the page has moved on. It carries no game data.
class FakeSocket {
  static OPEN = 1
  static all = []
  constructor(url) {
    this.url = url
    this.game = url.split('/').pop()
    this.readyState = 0
    FakeSocket.all.push(this)
  }
  send() {}
  close() {
    if (this.readyState >= 2) return
    this.readyState = 2
    setTimeout(() => this.drop(), 30)
  }
  drop() {
    if (this.readyState === 3) return
    this.readyState = 3
    this.onclose?.()
  }
  open() {
    this.readyState = 1
    this.onopen?.()
  }
  message(type, data) {
    this.onmessage?.({ data: JSON.stringify({ type, data }) })
  }
}

const sockets = (game) => FakeSocket.all.filter((s) => s.game === game)
const notClosed = () => FakeSocket.all.filter((s) => s.readyState < 2).map((s) => s.game)
const wait = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
// The server: every new socket opens and gets its own game's history.
const answerNew = async () => {
  for (const s of FakeSocket.all.filter((x) => x.readyState === 0)) {
    await act(async () => {
      s.open()
      s.message('history', PLAYS[s.game])
    })
  }
}
const run = async (ms) => {
  for (let t = 0; t < ms; t += 100) {
    await answerNew()
    await wait(100)
  }
}
const gamesIn = (result) => [...new Set(result.current.plays.map((p) => p.game_id))]
const mount = (id = A) =>
  renderHook(({ gameId }) => useGameFeed(gameId, LIVE.status), { initialProps: { gameId: id } })

beforeEach(() => {
  FakeSocket.all = []
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
  vi.stubGlobal('WebSocket', FakeSocket)
  api.fetchPlays.mockReset().mockImplementation((id) => Promise.resolve(PLAYS[id]))
  api.fetchBoxScore.mockReset().mockResolvedValue(null)
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('useGameFeed: moving from one live game to another', () => {
  it('leaves one connection, to the game on screen, and never reconnects to the one before', async () => {
    const { rerender, result } = mount(A)
    await run(500)
    rerender({ gameId: B })
    await run(15_000)
    expect(sockets(A)).toHaveLength(1)
    expect(sockets(B)).toHaveLength(1)
    expect(notClosed()).toEqual([B])
    expect(result.current.connected).toBe(true)
  })

  it('stays at one connection after moving back and forth', async () => {
    const { rerender } = mount(A)
    await run(500)
    for (const gameId of [B, A, B]) {
      rerender({ gameId })
      await run(500)
    }
    await run(15_000)
    expect(FakeSocket.all).toHaveLength(4)
    expect(notClosed()).toEqual([B])
  })

  it("never shows the game before's plays, not even until the new ones arrive", async () => {
    const { rerender, result } = mount(A)
    await run(500)
    expect(gamesIn(result)).toEqual([A])
    api.fetchPlays.mockImplementation(() => new Promise(() => {}))
    rerender({ gameId: B })
    expect(gamesIn(result)).toEqual([])
    await run(15_000)
    expect(gamesIn(result)).toEqual([B])
    expect(result.current.plays).toHaveLength(BOS_SA.data.length)
  })

  it("ignores the game before's messages and answers that arrive late", async () => {
    const { rerender, result } = mount(A)
    await wait(0)
    const old = sockets(A)[0]
    let answerLate
    api.fetchPlays.mockImplementation((id) =>
      id === A ? new Promise((resolve) => { answerLate = () => resolve(LAL_MEM.data) }) : Promise.resolve(BOS_SA.data))
    // Not connected yet, so the 2s fallback asks for A's plays; the answer is on its way.
    await wait(2_100)
    expect(answerLate).toBeTypeOf('function')
    rerender({ gameId: B })
    await run(500)
    await act(async () => {
      answerLate()
      old.message('history', LAL_MEM.data)
      old.message('game_update', gamesLive.data.find((g) => g.status === 'live'))
    })
    expect(gamesIn(result)).toEqual([B])
    expect(result.current.gameUpdate).toBeNull()
  })

  it("drops the game before's box score and score update", async () => {
    api.fetchBoxScore.mockResolvedValueOnce(boxScore.data)
    const { rerender, result } = mount(A)
    await run(500)
    await act(async () => sockets(A)[0].message('game_update', gamesLive.data.find((g) => g.status === 'live')))
    expect(result.current.boxData).toBe(boxScore.data)
    expect(result.current.gameUpdate.status).toBe('live')
    rerender({ gameId: B })
    expect(result.current.boxData).toBeNull()
    expect(result.current.gameUpdate).toBeNull()
    expect(result.current.connected).toBe(false)
  })
})

describe('useGameFeed: one game', () => {
  it('reconnects to the same game after a real drop, and adds the plays it missed', async () => {
    const { result } = mount(A)
    const before = LAL_MEM.data.slice(0, 100)
    api.fetchPlays.mockResolvedValue(before)
    await act(async () => {
      sockets(A)[0].open()
      sockets(A)[0].message('history', before)
    })
    await act(async () => sockets(A)[0].drop())
    expect(result.current.connected).toBe(false)
    await run(1_000)
    expect(sockets(A)).toHaveLength(2)
    expect(result.current.connected).toBe(true)
    expect(result.current.plays).toHaveLength(LAL_MEM.data.length)
  })

  it('closes its connection and opens no other once the page is left', async () => {
    const { unmount } = mount(A)
    await run(500)
    unmount()
    await run(15_000)
    expect(FakeSocket.all).toHaveLength(1)
    expect(notClosed()).toEqual([])
  })
})

describe('useGameFeed: the box score of a live game', () => {
  const GAME = '401909297'
  const mountStatus = (status) =>
    renderHook((p) => useGameFeed(p.gameId, p.status), { initialProps: { gameId: GAME, status } })
  const points = (result) => result.current.boxData.home.totals.PTS
  beforeEach(() => api.fetchPlays.mockReset().mockResolvedValue([]))

  it('is asked for again every 15 seconds while the game is on', async () => {
    api.fetchBoxScore.mockResolvedValueOnce(BOX_LIVE.data).mockResolvedValue(BOX_FINAL.data)
    const { result } = mountStatus(LIVE.status)
    await wait(0)
    expect(points(result)).toBe(BOX_LIVE.data.home.totals.PTS)
    await wait(14_900)
    expect(api.fetchBoxScore).toHaveBeenCalledTimes(1)
    await wait(200)
    expect(api.fetchBoxScore).toHaveBeenCalledTimes(2)
    expect(points(result)).toBe(BOX_FINAL.data.home.totals.PTS)
  })

  it('keeps the last numbers when a refresh fails', async () => {
    api.fetchBoxScore.mockResolvedValueOnce(BOX_LIVE.data).mockRejectedValueOnce(new Error('offline')).mockResolvedValue(null)
    const { result } = mountStatus(LIVE.status)
    await wait(45_100)
    expect(api.fetchBoxScore).toHaveBeenCalledTimes(4)
    expect(points(result)).toBe(BOX_LIVE.data.home.totals.PTS)
  })

  it('once the game ends: the final numbers now, once more when no live copy can be left, then no more', async () => {
    api.fetchBoxScore.mockResolvedValue(BOX_LIVE.data)
    const { rerender, result } = mountStatus(LIVE.status)
    await wait(0)
    rerender({ gameId: GAME, status: FINAL.status })
    await wait(0)
    expect(api.fetchBoxScore).toHaveBeenCalledTimes(2)
    api.fetchBoxScore.mockResolvedValue(BOX_FINAL.data)
    await wait(15_100)
    expect(api.fetchBoxScore).toHaveBeenCalledTimes(3)
    expect(points(result)).toBe(BOX_FINAL.data.home.totals.PTS)
    await wait(120_000)
    expect(api.fetchBoxScore).toHaveBeenCalledTimes(3)
  })

  it('is asked for once on the page of a game that was already over', async () => {
    api.fetchBoxScore.mockResolvedValue(BOX_FINAL.data)
    mountStatus(FINAL.status)
    await wait(120_000)
    expect(api.fetchBoxScore).toHaveBeenCalledTimes(1)
  })

  it('stops when the page is left, and a late answer for the game before is ignored', async () => {
    api.fetchBoxScore.mockResolvedValueOnce(BOX_LIVE.data)
    const { rerender, result, unmount } = mountStatus(LIVE.status)
    await wait(0)
    let answerLate
    api.fetchBoxScore.mockImplementation((id) =>
      id === GAME ? new Promise((resolve) => { answerLate = () => resolve(BOX_FINAL.data) }) : Promise.resolve(null))
    await wait(15_100)
    rerender({ gameId: B, status: LIVE.status })
    await act(async () => answerLate())
    expect(result.current.boxData).toBeNull()
    unmount()
    const asked = api.fetchBoxScore.mock.calls.length
    await wait(120_000)
    expect(api.fetchBoxScore).toHaveBeenCalledTimes(asked)
  })
})

describe('useGameFeed: corrections and take-backs (BOS @ DAL, as the API sent them)', () => {
  const GAME = '401910065'
  // what a play says, in one line: a list of 350 objects is no readable difference
  const said = (plays) => plays.map((p) => `${p.id} ${p.espn_order} ${p.description}`)
  const stored = (messages) => {
    const rows = new Map(FEED.history.map((p) => [p.id, p]))
    for (const { type, data } of messages) {
      if (type === 'play') rows.set(data.id, data)
      else if (type === 'play_update') data.forEach((p) => rows.set(p.id, p))
      else data.ids.forEach((id) => rows.delete(id))
    }
    return [...rows.values()].sort((a, b) => b.espn_order - a.espn_order)
  }
  const gone = FEED.messages.filter((m) => m.type === 'play_removed').flatMap((m) => m.data.ids)
  const mountGame = () => ({ ...mount(GAME), socket: () => sockets(GAME).at(-1) })
  const open = async () => {
    const { socket, ...hook } = mountGame()
    await act(async () => {
      socket().open()
      socket().message('history', FEED.history)
    })
    return { ...hook, socket, send: (messages) => act(async () => messages.forEach((m) => socket().message(m.type, m.data))) }
  }
  beforeEach(() => {
    api.fetchPlays.mockImplementation((id) => Promise.resolve(PLAYS[id] ?? FEED.history))
  })

  it('shows the stored plays after every message', async () => {
    const { result, send } = await open()
    for (let n = 0; n < FEED.messages.length; n += 1) {
      await send([FEED.messages[n]])
      expect(said(result.current.plays)).toEqual(said(stored(FEED.messages.slice(0, n + 1))))
    }
    expect(gone).toHaveLength(2)
  })

  it('a list read before them, answered after them, changes nothing back', async () => {
    let answer
    api.fetchPlays.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    const { result, send } = await open()
    await send(FEED.messages)
    await act(async () => answer(FEED.history))
    expect(said(result.current.plays)).toEqual(said(stored(FEED.messages)))
  })

  it('a list read before the history, answered after it, brings nothing back', async () => {
    let answer
    api.fetchPlays.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    const { result, socket } = mountGame()
    await act(async () => {
      socket().open()
      socket().message('history', stored(FEED.messages))
    })
    await act(async () => answer(FEED.history))
    expect(said(result.current.plays)).toEqual(said(stored(FEED.messages)))
  })

  it("another game's history says nothing about this one", async () => {
    const { result, rerender } = await open()
    rerender({ gameId: B })
    await wait(0)
    expect(result.current.plays).toHaveLength(PLAYS[B].length)
  })

  it('a list that cannot be read takes nothing away', async () => {
    api.fetchPlays.mockRejectedValue(new Error('offline'))
    const { result } = await open()
    expect(said(result.current.plays)).toEqual(said(stored([])))
  })

  it('while disconnected, the list it asks for corrects and takes out plays too', async () => {
    const { result, socket } = await open()
    await act(async () => socket().drop())
    for (let n = 1; n <= FEED.messages.length; n += 1) {
      api.fetchPlays.mockResolvedValue(stored(FEED.messages.slice(0, n)))
      await wait(2_000)
      expect(said(result.current.plays)).toEqual(said(stored(FEED.messages.slice(0, n))))
    }
    const same = result.current.plays
    await wait(2_000)
    expect(result.current.plays).toBe(same) // nothing new, nothing drawn again
    api.fetchPlays.mockResolvedValue([])
    await wait(2_000)
    expect(result.current.plays).toBe(same) // an empty answer is no news
  })

  it('reconnecting puts right what happened while the connection was down', async () => {
    api.fetchPlays.mockReturnValue(new Promise(() => {}))
    const { result, socket } = await open()
    await act(async () => socket().drop())
    await wait(600)
    await act(async () => {
      socket().open()
      socket().message('history', stored(FEED.messages))
    })
    expect(said(result.current.plays)).toEqual(said(stored(FEED.messages)))
  })

  it('a play taken out stays out, whatever older list or history still has it', async () => {
    const { result, socket, send } = await open()
    await send(FEED.messages)
    await act(async () => socket().message('history', FEED.history))
    expect(result.current.plays.filter((p) => gone.includes(p.id))).toEqual([])
  })

  it('once the game ends: the stored plays now and again half a minute later, then no more', async () => {
    const hook = renderHook(({ status }) => useGameFeed(GAME, status), { initialProps: { status: LIVE.status } })
    await act(async () => {
      sockets(GAME).at(-1).open()
      sockets(GAME).at(-1).message('history', FEED.history)
    })
    const asked = () => api.fetchPlays.mock.calls.length
    const before = asked()
    api.fetchPlays.mockResolvedValue(stored(FEED.messages.slice(0, 9)))
    hook.rerender({ status: FINAL.status })
    await wait(0)
    expect(said(hook.result.current.plays)).toEqual(said(stored(FEED.messages.slice(0, 9))))
    // the final reconcile comes after: what it corrected and took out is seen too
    api.fetchPlays.mockResolvedValue(stored(FEED.messages))
    await wait(29_900)
    expect(asked()).toBe(before + 1)
    await wait(200)
    expect(said(hook.result.current.plays)).toEqual(said(stored(FEED.messages)))
    await wait(300_000)
    expect(asked()).toBe(before + 2)
  })

  it('a game that was already over when the page opened is read once', async () => {
    renderHook(() => useGameFeed(GAME, FINAL.status))
    await wait(300_000)
    expect(api.fetchPlays).toHaveBeenCalledTimes(1)
  })

  it('the end of a game that is not on screen any more changes nothing', async () => {
    const hook = renderHook(({ id, status }) => useGameFeed(id, status), {
      initialProps: { id: GAME, status: LIVE.status },
    })
    await wait(0)
    hook.rerender({ id: GAME, status: FINAL.status })
    hook.rerender({ id: B, status: FINAL.status })
    api.fetchPlays.mockClear()
    await wait(60_000)
    expect(api.fetchPlays.mock.calls.filter(([id]) => id === GAME)).toEqual([])
    expect(hook.result.current.plays.every((p) => p.game_id === B)).toBe(true)
  })
})
