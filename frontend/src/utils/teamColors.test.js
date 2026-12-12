import { describe, it, expect } from 'vitest'
import { TEAM_COLORS, teamWash, feedWash, luminance, WASH_MAX_ALPHA, WASH_MAX_LUMINANCE } from './teamColors'

const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16))
const contrast = (a, b) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}
const mix = (top, base, a) => top.map((v, i) => Math.round(base[i] + (v - base[i]) * a))
const SURFACE_1 = rgb('#12151C')
const TEXT_2 = rgb('#A3A9B7')
const TEXT_3 = rgb('#838A97')

describe('teamWash (game header team washes)', () => {
  it('uses the team primary from TEAM_COLORS, and nothing for an unknown team', () => {
    expect(teamWash('TOR').color).toBe(TEAM_COLORS.TOR.primary)
    expect(teamWash('XYZ')).toBeNull()
  })

  it.each(Object.keys(TEAM_COLORS))('%s keeps header text at AA on its wash', (abbrev) => {
    const { color, strength } = teamWash(abbrev)
    const alpha = parseInt(strength, 10) / 100
    expect(alpha).toBeGreaterThanOrEqual(0)
    expect(alpha).toBeLessThanOrEqual(WASH_MAX_ALPHA)
    const bg = mix(rgb(color), SURFACE_1, alpha)
    expect(luminance(bg)).toBeLessThanOrEqual(WASH_MAX_LUMINANCE + 1e-9)
    expect(contrast(TEXT_2, bg)).toBeGreaterThanOrEqual(4.5) // records, venue
    expect(contrast(TEXT_3, bg)).toBeGreaterThanOrEqual(3) // the loser's large score
  })

  it('caps a pale primary (SA silver) well below a dark one (DEN navy)', () => {
    expect(parseInt(teamWash('SA').strength, 10)).toBeLessThan(parseInt(teamWash('DEN').strength, 10))
  })
})


describe('feedWash (the live feed\'s baskets)', () => {
  const CARD = [0x19, 0x19, 0x1c]
  const contrast = (a, b) => (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)
  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16))
  const mixed = (abbrev) => {
    const w = feedWash(abbrev)
    const a = Number.parseInt(w['--wash-strength'], 10) / 100
    return rgb(w['--wash']).map((v, i) => CARD[i] + (v - CARD[i]) * a)
  }

  it('shows on the card for every team, and keeps the text on it readable', () => {
    for (const abbrev of Object.keys(TEAM_COLORS)) {
      const wash = luminance(mixed(abbrev))
      expect(contrast(wash, luminance(CARD)), abbrev).toBeGreaterThanOrEqual(1.1)
      expect(contrast(wash, luminance(rgb('#B0B0B6'))), abbrev).toBeGreaterThanOrEqual(4.5)
      expect(wash, abbrev).toBeLessThanOrEqual(WASH_MAX_LUMINANCE + 0.001)
    }
  })

  it('is the main color where it shows, the second one where it does not', () => {
    expect(feedWash('BOS')['--wash']).toBe(TEAM_COLORS.BOS.primary)
    expect(feedWash('WSH')['--wash']).toBe(TEAM_COLORS.WSH.secondary)
    expect(feedWash('CHA')['--wash']).toBe(TEAM_COLORS.CHA.secondary)
  })

  it('is nothing for an unknown team', () => {
    expect(feedWash('XYZ')).toBeNull()
  })
})
