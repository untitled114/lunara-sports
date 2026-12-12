import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Link, MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { useVisitCounter } from './useVisitCounter'

// The counter inside a real router: one view per page, one person signal per page, and
// nothing for opted-out browsers or the household.

function Page() {
  useVisitCounter()
  const location = useLocation()
  return (
    <div>
      <p data-testid="where">{location.pathname + location.search + location.hash}</p>
      <Link to="/players">Players</Link>
    </div>
  )
}

const sent = []
let beacon
const BASE_NAVIGATOR = navigator

function browser(extra = {}) {
  // Each case starts from the same browser: no privacy signals unless the case adds one.
  vi.stubGlobal('navigator', { ...BASE_NAVIGATOR, sendBeacon: beacon, globalPrivacyControl: false, doNotTrack: null, ...extra })
}

function mount(entry = '/standings') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="*" element={<Page />} />
      </Routes>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  sent.length = 0
  beacon = vi.fn((url, blob) => {
    // jsdom's Blob has no text(); FileReader reads it.
    const reader = new FileReader()
    reader.onload = () => sent.push(JSON.parse(reader.result))
    reader.readAsText(blob)
    return true
  })
  browser()
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ status: 204 })))
  Object.defineProperty(document, 'referrer', { value: 'https://www.google.com/search?q=lunara', configurable: true })
})

afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('useVisitCounter', () => {
  it('sends one view per page, with the referring site on the first page only', async () => {
    mount('/standings')
    fireEvent.click(screen.getByRole('link', { name: 'Players' }))
    await waitFor(() => expect(sent).toHaveLength(2))
    const id = localStorage.getItem('lunara:visitor')
    expect(sent[0]).toMatchObject({ visitor_id: id, type: 'view', path: '/standings', referrer: 'www.google.com' })
    expect(sent[1]).toMatchObject({ visitor_id: id, type: 'view', path: '/players' })
    expect(sent[1]).not.toHaveProperty('referrer')
    expect(['phone', 'desktop']).toContain(sent[0].device)
  })

  it('sends one person signal per page, on the first scroll, tap, click or key', async () => {
    mount('/standings')
    act(() => {
      fireEvent.scroll(document.body)
      fireEvent.keyDown(document.body, { key: 'j' })
    })
    await waitFor(() => expect(sent).toHaveLength(2))
    expect(sent[1]).toMatchObject({ type: 'person', path: '/standings' })
  })

  it.each([
    ['Global Privacy Control', () => browser({ globalPrivacyControl: true })],
    ['Do Not Track', () => browser({ doNotTrack: '1' })],
    ['a household device', () => localStorage.setItem('lunara:household', '1')],
  ])('sends nothing under %s', async (_, setup) => {
    setup()
    mount('/standings')
    fireEvent.scroll(document.body)
    fireEvent.pointerDown(document.body)
    await new Promise((r) => setTimeout(r, 0))
    expect(beacon).not.toHaveBeenCalled()
  })

  it('sends no person signal once the device became household after the view', async () => {
    mount('/standings')
    await waitFor(() => expect(sent).toHaveLength(1))
    localStorage.setItem('lunara:household', '1')
    fireEvent.scroll(document.body)
    await new Promise((r) => setTimeout(r, 20))
    expect(sent).toHaveLength(1)
  })

  it("sends exactly one person signal per page, and none for a page it left", async () => {
    mount('/standings')
    fireEvent.click(screen.getByRole('link', { name: 'Players' }))
    fireEvent.scroll(document.body)
    fireEvent.keyDown(document.body, { key: 'j' })
    fireEvent.pointerDown(document.body)
    await new Promise((r) => setTimeout(r, 30))
    const persons = sent.filter((b) => b.type === 'person')
    expect(persons).toEqual([expect.objectContaining({ type: 'person', path: '/players' })])
  })

  it('the household link marks the device only for a right token, and cleans the address', async () => {
    fetch.mockResolvedValueOnce({ status: 204 })
    const { unmount } = mount('/#household=first-device')
    await waitFor(() => expect(localStorage.getItem('lunara:household')).toBe('1'))
    expect(fetch.mock.calls[0][0]).toMatch(/\/visits\/household$/)
    expect(fetch.mock.calls[0][1]).toMatchObject({ method: 'POST', body: 'first-device' })
    expect(screen.getByTestId('where').textContent).toBe('/')
    expect(beacon).not.toHaveBeenCalled()
    unmount()
    localStorage.clear()

    for (const answer of [() => Promise.resolve({ status: 404 }), () => Promise.reject(new Error('offline'))]) {
      fetch.mockImplementationOnce(answer)
      const { unmount: done } = mount('/#household=wrong')
      await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/'))
      await new Promise((r) => setTimeout(r, 0))
      expect(localStorage.getItem('lunara:household')).toBeNull()
      done()
    }
  })
})
