import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { checkHousehold, deviceType, optedOut, referrerHost, sendVisit, visitorId } from './visits'

// The site's own visitor counter: what it decides in the browser, before anything is sent.

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('visitorId', () => {
  it('keeps one random id for this site in local storage', () => {
    const first = visitorId()
    expect(first).toMatch(/^[0-9a-f-]{36}$/)
    expect(visitorId()).toBe(first)
    expect(localStorage.getItem('lunara:visitor')).toBe(first)
  })

  it('gives no id, and does not throw, when local storage is unavailable', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('SecurityError')
    })
    expect(visitorId()).toBeNull()
  })
})

describe('optedOut', () => {
  it('honors Global Privacy Control and Do Not Track', () => {
    expect(optedOut({})).toBe(false)
    expect(optedOut({ globalPrivacyControl: true })).toBe(true)
    expect(optedOut({ doNotTrack: '1' })).toBe(true)
    expect(optedOut({ doNotTrack: '0' })).toBe(false)
  })
})

describe('deviceType', () => {
  it("uses the browser's own mobile flag, then the screen width", () => {
    expect(deviceType({ userAgentData: { mobile: true } }, 1280)).toBe('phone')
    expect(deviceType({ userAgentData: { mobile: false } }, 390)).toBe('desktop')
    expect(deviceType({}, 390)).toBe('phone')
    expect(deviceType({}, 1280)).toBe('desktop')
  })

  it('counts a phone in landscape as a phone, and a tablet as desktop', () => {
    const iphone = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1'
    const pixel = 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36'
    const ipad = 'Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1'
    expect(deviceType({ userAgent: iphone }, 844)).toBe('phone')
    expect(deviceType({ userAgent: pixel }, 915)).toBe('phone')
    expect(deviceType({ userAgent: ipad }, 1024)).toBe('desktop')
  })
})

describe('referrerHost', () => {
  it('keeps only the host of another site', () => {
    expect(referrerHost('https://www.google.com/search?q=lunara', 'www.lunara-app.com')).toBe('www.google.com')
    expect(referrerHost('https://www.lunara-app.com/standings', 'www.lunara-app.com')).toBeNull()
    expect(referrerHost('', 'www.lunara-app.com')).toBeNull()
    expect(referrerHost('not a url', 'www.lunara-app.com')).toBeNull()
  })
})

describe('sendVisit', () => {
  beforeEach(() => vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ status: 204 }))))

  it('sends a plain-text beacon to the API', () => {
    const beacon = vi.fn(() => true)
    vi.stubGlobal('navigator', { ...navigator, sendBeacon: beacon })
    sendVisit({ type: 'view', path: '/standings' })
    const [url, blob] = beacon.mock.calls[0]
    expect(url).toMatch(/\/visits$/)
    expect(blob.type).toBe('text/plain')
    expect(fetch).not.toHaveBeenCalled()
  })

  it('falls back to a keepalive fetch when there is no beacon, and never throws', () => {
    vi.stubGlobal('navigator', { ...navigator, sendBeacon: undefined })
    sendVisit({ type: 'view', path: '/standings' })
    const [url, init] = fetch.mock.calls[0]
    expect(url).toMatch(/\/visits$/)
    expect(init).toMatchObject({ method: 'POST', keepalive: true, body: JSON.stringify({ type: 'view', path: '/standings' }) })
    fetch.mockImplementation(() => {
      throw new Error('offline')
    })
    expect(() => sendVisit({ type: 'view', path: '/' })).not.toThrow()
  })
})

describe('checkHousehold', () => {
  it('sends the token in the body, never in an address', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ status: 204 })))
    expect(await checkHousehold('first-device')).toBe(true)
    const [url, init] = fetch.mock.calls[0]
    expect(url).toMatch(/\/visits\/household$/)
    expect(init).toMatchObject({ method: 'POST', body: 'first-device' })
    fetch.mockResolvedValueOnce({ status: 404 })
    expect(await checkHousehold('wrong')).toBe(false)
    fetch.mockRejectedValueOnce(new Error('offline'))
    expect(await checkHousehold('first-device')).toBe(false)
  })
})
