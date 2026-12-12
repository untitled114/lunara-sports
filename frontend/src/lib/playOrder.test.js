import { describe, it, expect } from 'vitest'
import { mergePlays, mergeHistory, newestFirst, oldestFirst, playTime } from './playOrder'
import FEED from '@/test/fixtures/feed-401910065.json'

describe('play order', () => {
  it("uses ESPN's list position when a play has one, else the sequence number", () => {
    expect(playTime({ espn_order: 5, sequence_number: 9 })).toBe(5)
    expect(playTime({ espn_order: null, sequence_number: 9 })).toBe(9)
    expect(playTime({ sequence_number: 9 })).toBe(9)
  })

  it('sorts oldest or newest first', () => {
    const plays = [{ espn_order: 2 }, { espn_order: 0 }, { espn_order: 1 }]
    expect([...plays].sort(oldestFirst).map(playTime)).toEqual([0, 1, 2])
    expect([...plays].sort(newestFirst).map(playTime)).toEqual([2, 1, 0])
  })

  it('keeps a late play that took over a shown play\'s number, and the shown play too', () => {
    const shown = [
      { id: 11, sequence_number: 3, espn_order: 3 },
      { id: 10, sequence_number: 2, espn_order: 2 },
    ]
    // ESPN inserted play 12 before play 10 and gave it play 10's old number
    const late = { id: 12, sequence_number: 2, espn_order: 1 }
    expect(mergePlays(shown, [late]).map((p) => p.id)).toEqual([11, 10, 12])
  })

  it('a renumbered copy of a play replaces the old one', () => {
    const merged = mergePlays([{ id: 10, sequence_number: 2, espn_order: 1 }], [
      { id: 10, sequence_number: 3, espn_order: 2 },
    ])
    expect(merged).toEqual([{ id: 10, sequence_number: 3, espn_order: 2 }])
  })
})


describe('corrections (BOS @ DAL, as the API sent them)', () => {
  const said = (text) =>
    FEED.messages.flatMap((m) => (m.type === 'play' ? [m.data] : m.data)).find((p) => p.description === text)
  const first = said('makes 23-foot shot')
  const corrected = said('Sam Hauser makes 23-foot shot (Hugo Gonzalez assists)')
  const list = mergePlays([], FEED.history)
  const ids = (plays) => plays.map((p) => p.id)

  it('a corrected play takes its place, whichever copy comes first', () => {
    expect(first.id).toBe(corrected.id)
    for (const copies of [[first, corrected], [corrected, first]]) {
      const merged = mergePlays(mergePlays(list, [copies[0]]), [copies[1]])
      expect(merged.filter((p) => p.id === first.id)).toEqual([corrected])
    }
  })

  it('a copy without a stamp (an older API) still replaces', () => {
    const plain = ({ updated_at: _, ...play }) => play
    expect(mergePlays([plain(first)], [plain(corrected)])).toEqual([plain(corrected)])
    expect(mergePlays([first], [plain(corrected)])).toEqual([plain(corrected)]) // an API taken back to an older release
  })

  describe('a history after a lost connection', () => {
    const gone = FEED.messages.find((m) => m.type === 'play_removed').data.ids[0]
    const later = FEED.history.filter((p) => p.id !== gone)

    it('takes out a play that was taken back meanwhile, and corrects the rest', () => {
      expect(list.some((p) => p.id === gone)).toBe(true)
      expect(ids(mergeHistory(list, later))).toEqual(ids(mergePlays([], later)))
    })

    it('keeps a play that arrived after it was read', () => {
      const merged = mergeHistory(mergePlays(list, [first]), later)
      expect(merged[0]).toBe(first)
      expect(merged.some((p) => p.id === gone)).toBe(false)
    })

    it('keeps the plays from before its first one', () => {
      const late = [...FEED.history].sort((a, b) => a.espn_order - b.espn_order).slice(-100)
      expect(ids(mergeHistory(list, late))).toEqual(ids(list))
    })

    it('says nothing when it is empty', () => {
      expect(mergeHistory(list, [])).toBe(list)
    })
  })
})
