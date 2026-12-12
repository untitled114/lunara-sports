import '@testing-library/jest-dom/vitest'
import { afterEach, beforeEach, expect } from 'vitest'
import { cleanup } from '@testing-library/react'
import { watchConsole } from './consoleGuard'

// A test that writes to console.error or console.warn fails: React and the libraries report
// deprecations there, so a deprecation is fixed while it is still a warning. A test that
// expects a message watches the console itself (watchConsole) and checks what it collected.
let watch
beforeEach(() => {
  watch = watchConsole()
})

// RTL's own auto-cleanup only registers when a *global* `afterEach` exists (it does
// `typeof afterEach === 'function'`); this project's vitest config doesn't set
// `test.globals: true`, so without this it never runs and every test after the first
// that queries by role/text risks matching leftover nodes from earlier renders.
afterEach(() => {
  cleanup()
  expect(watch.stop(), 'console.error and console.warn during the test').toEqual([])
})
