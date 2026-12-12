import { useEffect, useRef, useState } from "react";
import { fetchPlays, fetchBoxScore } from "@/services/api";
import { useTheme } from '@/context/ThemeContext';
import { mergeHistory, mergePlays, samePlays } from "@/lib/playOrder";
import { hasStarted } from "@/lib/gameMath";

const WS_URL = import.meta.env.VITE_WS_URL || "ws://localhost:8000";

const MAX_RETRIES = 10;
const BASE_DELAY = 500;
const MAX_DELAY = 10000;
const BOX_SCORE_MS = 15000;
const FINAL_PLAYS_MS = 30000;

/**
 * @param {string} gameId
 * @param {string} status - "live" | "halftime" | "final" | "scheduled"
 */
export function useGameFeed(gameId, status = "scheduled") {
  const { refreshInterval } = useTheme();
  const [plays, setPlays] = useState([]);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState(null);
  const [gameUpdate, setGameUpdate] = useState(null);
  const [boxData, setBoxData] = useState(null);

  // Moving to another game starts empty: nothing of the game before is ever rendered.
  const [shownGame, setShownGame] = useState(gameId);
  if (shownGame !== gameId) {
    setShownGame(gameId);
    setPlays([]);
    setConnected(false);
    setError(null);
    setGameUpdate(null);
    setBoxData(null);
  }

  // Plays taken back, by row id (an id is never used again): an older list may still have them.
  const removed = useRef(new Set());
  const kept = (list) => list.filter((p) => !removed.current.has(p.id));
  const history = useRef({ gameId: null, plays: [] }); // the last one a connection began with
  // The stored plays, all of them: what is shown becomes exactly that.
  const showAll = (data) => {
    if (!Array.isArray(data) || !data.length) return;
    const sorted = mergePlays([], kept(data));
    setPlays((prev) => (samePlays(prev, sorted) ? prev : sorted));
  };

  const isLive = status === "live" || status === "halftime";
  const started = hasStarted(status);

  // Always do an initial REST fetch for plays (any status with a gameId)
  useEffect(() => {
    if (!gameId) return;
    let cancelled = false;
    fetchPlays(gameId)
      .then((data) => {
        if (cancelled || !Array.isArray(data)) return;
        const joined = history.current.gameId === gameId ? history.current.plays : [];
        // It may be older than the history, which then says what was taken back since.
        setPlays((prev) => kept(mergeHistory(mergePlays(prev, data), joined)));
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [gameId]);

  // The box score once the game has tipped off (the API has none before; asking earlier only
  // earns a 404) and every 15s while it is on. When it ends: the final numbers now, and once
  // more when the API's live copy of them (10s) is gone.
  const liveGame = useRef(null);
  useEffect(() => {
    if (!gameId || !started) return;
    let cancelled = false;
    const load = () => {
      fetchBoxScore(gameId)
        .then((data) => {
          if (!cancelled && data) setBoxData(data);
        })
        .catch(() => {});
    };
    load();
    let interval = null;
    let last = null;
    if (isLive) {
      liveGame.current = gameId;
      interval = setInterval(load, BOX_SCORE_MS);
    } else if (liveGame.current === gameId) {
      last = setTimeout(load, BOX_SCORE_MS);
    }
    return () => {
      cancelled = true;
      clearInterval(interval);
      clearTimeout(last);
    };
  }, [gameId, started, isLive]);

  // When it ends: ESPN's final list replaces what it corrected or dropped, some seconds after the
  // connection is closed. The stored plays now, and once more when that is done.
  useEffect(() => {
    if (!gameId || status !== "final" || liveGame.current !== gameId) return;
    let cancelled = false;
    const load = () => {
      fetchPlays(gameId)
        .then((data) => {
          if (!cancelled) showAll(data);
        })
        .catch(() => {});
    };
    load();
    const last = setTimeout(load, FINAL_PLAYS_MS);
    return () => {
      cancelled = true;
      clearTimeout(last);
    };
  }, [gameId, status]);

  // REST polling fallback - only when WS is DISCONNECTED and game is live
  useEffect(() => {
    if (!isLive || !gameId || connected) return;
    let cancelled = false;

    const poll = () => {
      fetchPlays(gameId)
        .then((data) => {
          if (!cancelled) showAll(data);
        })
        .catch(() => {});
    };

    const intervalMs = (refreshInterval || 2) * 1000;
    const id = setInterval(poll, intervalMs);

    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [gameId, isLive, refreshInterval, connected]);

  // WebSocket for live games (provides instant updates when available). Each run of this
  // effect owns its socket, retry timer and ping: a browser reports a socket closed only
  // after the page has moved on, so a handler of a run that ended must do nothing. (Sharing
  // them let the game before reconnect itself and close the new game's socket, in turns.)
  useEffect(() => {
    if (!isLive || !gameId) return;
    let active = true;
    let ws = null;
    let retryTimer = null;
    let retries = 0;

    const open = () => {
      ws = new WebSocket(`${WS_URL}/ws/${gameId}`);

      ws.onopen = () => {
        if (!active) return;
        setConnected(true);
        setError(null);
        retries = 0;
      };

      ws.onclose = () => {
        if (!active) return;
        setConnected(false);
        if (retries < MAX_RETRIES) {
          const delay = Math.min(BASE_DELAY * Math.pow(2, retries), MAX_DELAY);
          retries++;
          retryTimer = setTimeout(open, delay);
        }
      };

      ws.onerror = () => {};

      ws.onmessage = (event) => {
        if (!active) return;

        try {
          const msg = JSON.parse(event.data);

          if (msg.type === "history" && Array.isArray(msg.data)) {
            history.current = { gameId, plays: msg.data };
            setPlays((prev) => kept(mergeHistory(prev, msg.data)));
          } else if (msg.type === "play" && msg.data && !Array.isArray(msg.data)) {
            setPlays((prev) => mergePlays(prev, [msg.data]));
          } else if (msg.type === "play_update" && Array.isArray(msg.data)) {
            setPlays((prev) => mergePlays(prev, msg.data));
          } else if (msg.type === "play_removed" && Array.isArray(msg.data?.ids)) {
            msg.data.ids.forEach((id) => removed.current.add(id));
            setPlays(kept);
          } else if (msg.type === "game_update" && msg.data) {
            setGameUpdate(msg.data);
          }
        } catch {
          // Ignore malformed messages
        }
      };
    };

    open();
    // Ping to keep the socket alive (every 15s)
    const ping = setInterval(() => {
      if (ws.readyState === WebSocket.OPEN) ws.send("ping");
    }, 15000);

    return () => {
      active = false;
      clearTimeout(retryTimer);
      clearInterval(ping);
      ws.close();
    };
  }, [gameId, isLive]);

  return { plays, connected: isLive ? connected : status === "final", error, gameUpdate, boxData };
}
