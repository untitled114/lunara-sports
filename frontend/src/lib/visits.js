import { API_URL } from '@/services/api';

// The site's own visitor counter (see the Privacy page). A random id for this site lives in
// local storage; nothing is sent for browsers that ask not to be tracked or for the household.
// Counting must never slow or break a page, so every step here swallows its own failures.

const ID_KEY = 'lunara:visitor';
const HOUSEHOLD_KEY = 'lunara:household';

function store() {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function visitorId() {
  try {
    const s = store();
    if (!s) return null;
    let id = s.getItem(ID_KEY);
    if (!id) {
      id = crypto.randomUUID();
      s.setItem(ID_KEY, id);
    }
    return id;
  } catch {
    return null;
  }
}

export function optedOut(nav = navigator) {
  return nav.globalPrivacyControl === true || nav.doNotTrack === '1';
}

export function isHousehold() {
  try {
    return store()?.getItem(HOUSEHOLD_KEY) === '1';
  } catch {
    return false;
  }
}

export function markHousehold() {
  try {
    store()?.setItem(HOUSEHOLD_KEY, '1');
  } catch {
    // no storage: the device keeps being counted
  }
}

// Phone markers in the user agent, for browsers without userAgentData (Safari, Firefox), so a
// phone held sideways still counts as a phone. Tablets count as desktop.
const PHONE_AGENT = /iPhone|iPod|Android.+Mobile|Windows Phone|Mobile.+Firefox/i;

export function deviceType(nav = navigator, width = window.innerWidth) {
  if (typeof nav.userAgentData?.mobile === 'boolean') return nav.userAgentData.mobile ? 'phone' : 'desktop';
  if (PHONE_AGENT.test(nav.userAgent || '')) return 'phone';
  return width < 640 ? 'phone' : 'desktop';
}

export function referrerHost(referrer = document.referrer, ownHost = window.location.hostname) {
  try {
    const host = new URL(referrer).hostname.toLowerCase();
    return host && host !== ownHost ? host : null;
  } catch {
    return null;
  }
}

export function sendVisit(body) {
  try {
    const url = `${API_URL}/visits`;
    const data = JSON.stringify(body);
    if (navigator.sendBeacon?.(url, new Blob([data], { type: 'text/plain' }))) return;
    fetch(url, { method: 'POST', body: data, keepalive: true, headers: { 'content-type': 'text/plain' } }).catch(() => {});
  } catch {
    // counting never breaks a page
  }
}

export async function checkHousehold(token) {
  try {
    // The token travels in the body, so no address or server log holds it.
    const res = await fetch(`${API_URL}/visits/household`, {
      method: 'POST',
      body: token,
      headers: { 'content-type': 'text/plain' },
    });
    return res.status === 204;
  } catch {
    return false;
  }
}
