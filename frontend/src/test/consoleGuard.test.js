import { describe, expect, it } from 'vitest'
import { watchConsole } from './consoleGuard'

describe('watchConsole', () => {
  it('collects what is written to console.error and console.warn, formatted as the console would', () => {
    const watch = watchConsole()
    console.error('Warning: %s is deprecated.', 'findDOMNode')
    console.warn('a', 2)
    expect(watch.stop()).toEqual([
      'console.error: Warning: findDOMNode is deprecated.',
      'console.warn: a 2',
    ])
  })

  it('puts the console back when it stops', () => {
    const { error, warn } = console
    watchConsole().stop()
    expect([console.error, console.warn]).toEqual([error, warn])
  })
})
