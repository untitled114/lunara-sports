import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect } from 'vitest'

// The labels' real colors, from the stylesheets: each must be readable on its own tint.
const css = readFileSync(resolve(__dirname, '../styles.css'), 'utf8')
const tokens = readFileSync(resolve(__dirname, 'tokens.css'), 'utf8')
const token = (name) => tokens.match(new RegExp(`--${name}: (#[0-9A-F]{6})`, 'i'))[1]
const rgb = (hex) => [1, 3, 5].map((i) => Number.parseInt(hex.slice(i, i + 2), 16))
const luminance = (c) =>
  c.map((v) => v / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)).reduce((s, v, i) => s + v * [0.2126, 0.7152, 0.0722][i], 0)
const contrast = (a, b) => (Math.max(luminance(a), luminance(b)) + 0.05) / (Math.min(luminance(a), luminance(b)) + 0.05)

describe('the labels in the feed', () => {
  it.each(['miss', 'foul', 'turnover', 'block', 'steal', 'rebound'])('%s is readable on its tint, and its border shows', (kind) => {
    const rule = [...css.matchAll(/([^{}]+)\{([^}]*)\}/g)].filter(([, s]) => s.split(',').some((x) => x.trim() === `.feed-label-${kind}`)).map(([, , b]) => b).join(';')
    const read = (name) => rule.match(new RegExp(`--${name}: ([^;]+)`))?.[1].trim()
    const color = rgb(token(read('label').match(/var\(--([a-z0-9-]+)\)/)[1]))
    const ink = rgb(token((read('label-ink') ?? read('label')).match(/var\(--([a-z0-9-]+)\)/)[1]))
    const tint = Number.parseInt(read('label-tint') ?? css.match(/--label-tint, (\d+)%/)[1], 10) / 100
    const card = rgb(token('surface-card'))
    const under = card.map((v, i) => Math.round(v + (color[i] - v) * tint))
    expect(contrast(ink, under)).toBeGreaterThanOrEqual(4.5)
    expect(contrast(color, card)).toBeGreaterThanOrEqual(3)
  })
})
