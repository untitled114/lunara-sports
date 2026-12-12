import { format } from 'node:util'

// Collects what is written to console.error and console.warn until stop(), which puts the
// console back and returns the lines. React and the libraries report deprecations there.
export function watchConsole() {
  const lines = []
  const saved = { error: console.error, warn: console.warn }
  for (const level of Object.keys(saved)) {
    console[level] = (...args) => lines.push(`console.${level}: ${format(...args)}`)
  }
  return {
    stop() {
      Object.assign(console, saved)
      return lines
    },
  }
}
