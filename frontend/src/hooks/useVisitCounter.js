import { useEffect, useRef } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  checkHousehold,
  deviceType,
  isHousehold,
  markHousehold,
  optedOut,
  referrerHost,
  sendVisit,
  visitorId,
} from '@/lib/visits';

const PERSON_EVENTS = ['scroll', 'pointerdown', 'touchstart', 'keydown'];

function householdToken(hash) {
  return new URLSearchParams((hash || '').replace(/^#/, '')).get('household');
}

// One page view per page, and one person signal on the first scroll, tap, click or key on it.
// Scroll events do not bubble, so the listeners run in the capture phase on the window.
export function useVisitCounter() {
  const location = useLocation();
  const navigate = useNavigate();
  const firstPage = useRef(true);

  // The household link (/#household=<token>): the part after # never leaves the browser, so
  // no server log holds the token. Mark this device if the API says the token is right, then
  // take the token out of the address either way.
  useEffect(() => {
    const token = householdToken(location.hash);
    if (!token) return;
    checkHousehold(token).then((ok) => ok && markHousehold());
    navigate({ pathname: location.pathname, search: location.search, hash: '' }, { replace: true });
  }, [location.hash, location.pathname, location.search, navigate]);

  useEffect(() => {
    if (householdToken(location.hash)) return undefined;
    if (optedOut() || isHousehold()) return undefined;
    const id = visitorId();
    if (!id) return undefined;
    const path = location.pathname;
    const view = { visitor_id: id, type: 'view', path, device: deviceType() };
    if (firstPage.current) {
      firstPage.current = false;
      const referrer = referrerHost();
      if (referrer) view.referrer = referrer;
    }
    sendVisit(view);

    let done = false;
    const stop = () => PERSON_EVENTS.forEach((e) => window.removeEventListener(e, onPerson, true));
    function onPerson() {
      if (done) return;
      done = true;
      stop();
      if (!isHousehold()) sendVisit({ visitor_id: id, type: 'person', path });
    }
    PERSON_EVENTS.forEach((e) => window.addEventListener(e, onPerson, { capture: true, passive: true }));
    return stop;
    // A new page is a new pathname; the search part (filters, sorts) is the same page.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.pathname]);
}
