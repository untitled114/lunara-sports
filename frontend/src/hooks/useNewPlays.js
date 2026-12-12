import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { READING_PX } from "@/components/sport/KeepPlace";

const GLOW_MS = 4000;

export const newPlays = (n) => `${n} new ${n === 1 ? "play" : "plays"}`;

/**
 * What is new in a newest-first list of plays: the newest one glows for a while, and what came
 * while the list is being read is counted (KeepPlace keeps the list where it is).
 *
 * `listRef`: the scrolling list. Plays found when the page opens, or filled in lower down, are
 * not new, and neither is a play that was corrected.
 */
export function useNewPlays(plays, listRef) {
  const known = useRef(null);
  const [freshId, setFreshId] = useState(null);
  const [unseen, setUnseen] = useState(0);
  const [announced, setAnnounced] = useState("");
  const [arrivedAt, setArrivedAt] = useState(null);

  useLayoutEffect(() => {
    const list = listRef.current;
    const ids = plays.map((p) => p.id);
    if (known.current === null) {
      if (ids.length) known.current = new Set(ids);
      return;
    }
    const first = ids.findIndex((id) => known.current.has(id));
    const added = first === -1 ? ids : ids.slice(0, first);
    ids.forEach((id) => known.current.add(id));
    if (!added.length) return;

    setFreshId(added[0]);
    setArrivedAt(Date.now());
    setAnnounced(newPlays(added.length));
    if (list && list.scrollTop > READING_PX) {
      setUnseen((n) => n + added.length);
    } else if (list) {
      list.scrollTop = 0;
    }
  }, [plays, listRef]);

  useEffect(() => {
    if (freshId === null) return undefined;
    const id = setTimeout(() => setFreshId(null), GLOW_MS);
    return () => clearTimeout(id);
  }, [freshId]);

  const onScroll = useCallback((e) => {
    if (e.currentTarget.scrollTop <= READING_PX) setUnseen(0);
  }, []);
  const showNew = useCallback(() => {
    if (listRef.current) listRef.current.scrollTop = 0;
    setUnseen(0);
  }, [listRef]);

  return { freshId, unseen, announced, arrivedAt, onScroll, showNew };
}

/** The seconds since `at`, counted every second while `active`. */
export function useSecondsSince(at, active) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return undefined;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [active, at]);
  return Math.max(0, Math.floor((now - at) / 1000));
}

export const agoText = (seconds) =>
  seconds < 60 ? `Last play ${seconds}s ago` : `Last play ${Math.floor(seconds / 60)}m ago`;
