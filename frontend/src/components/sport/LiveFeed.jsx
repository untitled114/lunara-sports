import { useRef, useEffect, useState, useMemo } from "react";
import { useGameFeed } from "@/hooks/useGameFeed";
import { agoText, newPlays, useNewPlays, useSecondsSince } from "@/hooks/useNewPlays";
import { fetchBoxScore, fetchPlays } from "@/services/api";
import { useTheme } from "@/context/ThemeContext";
import { feedWash, getLogoUrl, getHeadshotUrl, playerIdFromHeadshot } from "@/utils/teamColors";
import { hasStarted, periodLabel } from "@/lib/gameMath";
import { KeepPlace } from "./KeepPlace";
import { PlayerLink } from "@/components/sport/PlayerLink";
import { KIND_WORD, playKind, rebound } from "@/lib/playKind";
import { countText, runningStats } from "@/lib/playStats";
import { Card, Badge, PageState } from "@/components/ui";

/* --- Headshot Lookup --- */

// A lookup by player name of one value per box score player: the full name, and the last
// name too where only one player in the game has it (two Williamses link nobody by "Williams").
const lastNameKey = (name) => {
  const parts = name.split(" ");
  return parts.length >= 2 ? `_L_${parts.slice(1).join(" ").toLowerCase()}` : null;
};

function buildNameMap(boxData, valueOf) {
  const map = {};
  if (!boxData) return map;
  const players = [...(boxData.home?.players || []), ...(boxData.away?.players || [])].filter((p) => p.name);
  const lastNames = {};
  for (const p of players) {
    const key = lastNameKey(p.name);
    if (key) lastNames[key] = (lastNames[key] || 0) + 1;
  }
  for (const p of players) {
    const value = valueOf(p);
    if (!value) continue;
    map[p.name] = value;
    const key = lastNameKey(p.name);
    if (key && lastNames[key] === 1) map[key] = value;
  }
  return map;
}

const buildHeadshotMap = (boxData) => buildNameMap(boxData, (p) => (p.headshot_url ? getHeadshotUrl(p.headshot_url) : null));
export const buildIdMap = (boxData) => buildNameMap(boxData, (p) => p.id || playerIdFromHeadshot(p.headshot_url));

// A player's name in the feed: a link to the player when the box score knows them, plain text
// otherwise. Inside a sentence it keeps a dotted underline, so it is not told apart by color alone;
// on a line of its own it needs none.
function FeedName({ name, ids, inText = false, children }) {
  const id = findByName(name, ids);
  if (!id) return <span>{children}</span>;
  const underline = inText ? "underline decoration-dotted underline-offset-2 " : "";
  return (
    <PlayerLink id={id} className={`${underline}hover:text-accent transition-colors`}>
      {children}
    </PlayerLink>
  );
}

const SUBSTITUTION = /^(.+?) enters the game for (.+?)\.?$/;

export function findByName(name, map) {
  if (!name || !map) return null;
  if (map[name]) return map[name];
  const parts = name.split(" ");
  if (parts.length >= 2) {
    const key = `_L_${parts.slice(1).join(" ").toLowerCase()}`;
    if (map[key]) return map[key];
  }
  return null;
}

/* --- Helpers --- */

function abbr(full) {
  if (!full) return "";
  const p = full.split(" ");
  return p.length < 2 ? full : `${p[0][0]}. ${p.slice(1).join(" ")}`;
}

function parseAssist(desc = "") {
  const m = desc.match(/\(([^)]+)\s+assists?\)/i);
  return m ? m[1].trim() : null;
}

/* --- Lead Context --- */

function getLeadCtx(play, prevPlay, homeTeam) {
  const d = (play.description || "").toLowerCase();
  const scoring = d.includes("makes");
  const miss = d.includes("misses");
  if (!scoring && !miss) return "";

  const h = play.home_score ?? 0;
  const a = play.away_score ?? 0;

  if (scoring && prevPlay) {
    const ph = prevPlay.home_score ?? 0;
    const pa = prevPlay.away_score ?? 0;
    if (h > ph && ph <= pa && h > a) return "lead-taking ";
    if (a > pa && pa <= ph && a > h) return "lead-taking ";
  }

  if (miss) {
    if (h === a) return "lead-taking ";
    const isThree = d.includes("three point") || d.includes("3-point");
    const isHome = play.team === homeTeam;
    const deficit = isHome ? a - h : h - a;
    if (deficit > 0 && deficit <= (isThree ? 2 : 1)) return "lead-taking ";
  }

  return "";
}

/* --- Play Title --- */

function buildTitle(description = "", ctx = "") {
  const d = description.toLowerCase();

  if (d.includes("enters the game")) return { t: "Substitution", c: "sub" };
  if (d.includes("gains possession") || d.includes("vs.")) return { t: "Jump ball", c: "sub" };
  if (d.includes("timeout")) return { t: "Timeout", c: "timeout" };

  const dm = d.match(/(\d+)-?foot/);
  const dist = dm ? `${dm[1]}'` : "";
  const distN = dm ? +dm[1] : 0;
  const fb = d.includes("fast break") ? "fastbreak " : "";

  if (d.includes("makes")) {
    if (d.includes("free throw")) {
      const fm = d.match(/free throw (\d) of (\d)/);
      return { t: fm ? `Free throw (${fm[1]}/${fm[2]})` : "Free throw", c: "score" };
    }
    const Cap = ctx ? ctx.charAt(0).toUpperCase() + ctx.slice(1) : "";
    if (d.includes("three point") || d.includes("3-point") || d.includes("3pt")) {
      return { t: distN >= 27 ? `${Cap}${dist} bomb`.trim() : `${Cap}${dist} ${fb}three`.trim(), c: "three" };
    }
    if (d.includes("dunk")) return { t: `${Cap}${d.includes("alley oop") ? "Alley-oop dunk" : "Dunk"}`.trim(), c: "score" };
    if (d.includes("layup")) return { t: `${Cap}${d.includes("driving") ? "Driving layup" : "Layup"}`.trim(), c: "score" };
    if (d.includes("hook")) return { t: `${Cap}${dist} hook shot`.trim(), c: "score" };
    if (d.includes("tip")) return { t: `${Cap}Tip-in`.trim(), c: "score" };
    if (d.includes("pullup")) return { t: `${Cap}${dist} pullup`.trim(), c: "score" };
    if (d.includes("step back")) return { t: `${Cap}${dist} step-back`.trim(), c: "score" };
    if (d.includes("fade")) return { t: `${Cap}${dist} fadeaway`.trim(), c: "score" };
    if (d.includes("float")) return { t: `${Cap}${dist} floater`.trim(), c: "score" };
    return { t: `${Cap}${dist} jumper`.trim() || "Made shot", c: "score" };
  }

  if (d.includes("misses")) {
    if (d.includes("free throw")) return { t: "Missed free throw", c: "miss" };
    if (d.includes("three point") || d.includes("3-point")) {
      return { t: `Missed ${dist} ${ctx}${fb}three`.trim(), c: "miss" };
    }
    if (d.includes("layup")) return { t: `Missed ${ctx}layup`.trim(), c: "miss" };
    if (d.includes("dunk")) return { t: `Missed ${ctx}dunk`.trim(), c: "miss" };
    return { t: `Missed ${dist} ${ctx}two`.trim().replace(/\s+/g, " "), c: "miss" };
  }

  if (d.includes("offensive rebound")) return { t: "Offensive rebound", c: "rebound" };
  if (d.includes("defensive rebound")) return { t: "Defensive rebound", c: "rebound" };
  if (d.includes("rebound")) return { t: "Rebound", c: "rebound" };
  if (d.includes("turnover") || d.includes("traveling")) {
    if (d.includes("lost ball")) return { t: "Lost ball turnover", c: "turnover" };
    if (d.includes("traveling")) return { t: "Traveling", c: "turnover" };
    if (d.includes("bad pass")) return { t: "Bad pass", c: "turnover" };
    return { t: "Turnover", c: "turnover" };
  }
  if (d.includes("block")) return { t: "Block", c: "block" };
  if (d.includes("steal")) return { t: "Steal", c: "steal" };
  if (d.includes("foul")) {
    if (d.includes("shooting")) return { t: "Shooting foul", c: "foul" };
    if (d.includes("offensive")) return { t: "Offensive foul", c: "foul" };
    if (d.includes("flagrant")) return { t: "Flagrant foul", c: "foul" };
    if (d.includes("technical")) return { t: "Technical foul", c: "foul" };
    return { t: "Personal foul", c: "foul" };
  }
  return { t: description?.split(" ").slice(1).join(" ") || "Play", c: "other" };
}

/* --- Play rows --- */

// A basket, on its team's color: its player, its title, who passed, then the score and clock.
function BasketRow({ play, prevPlay, homeTeam, statsSnap, headshotMap, idMap }) {
  const title = buildTitle(play.description, getLeadCtx(play, prevPlay, homeTeam)).t;
  const assist = parseAssist(play.description);
  const tl = play.team ? getLogoUrl(play.team) : null;
  const headshot = findByName(play.player_name, headshotMap);
  const stats = play.player_name && statsSnap ? statsSnap[play.player_name] : null;
  return (
    <div className="flex items-center gap-3 py-3">
      <FeedPhoto headshot={headshot} logo={tl} size="lg" />
      <div className="flex-1 min-w-0">
        <p className="t-body text-text-1" style={{ fontWeight: 600 }}>{title}</p>
        {play.player_name && (
          <p className="t-small text-text-2 flex items-center gap-1.5">
            {tl && <img src={tl} alt="" width={16} height={16} className="h-4 w-4 shrink-0" />}
            <span>
              <FeedName name={play.player_name} ids={idMap}>{abbr(play.player_name)}</FeedName>
              {stats && <span> &middot; {stats.pts} pt</span>}
            </span>
          </p>
        )}
        {assist && (
          <p className="t-small text-text-2">
            <FeedName name={assist} ids={idMap}>{abbr(assist)}</FeedName> assist
          </p>
        )}
      </div>
      <span className="shrink-0 text-right">
        <span className="block t-score text-text-1">{play.away_score ?? 0}-{play.home_score ?? 0}</span>
        <span className="block t-label tnum text-text-2">{periodLabel(play.quarter)} {play.clock ?? ""}</span>
      </span>
    </div>
  );
}

// Everything else that happened on the court: a label saying what it was, the player, and at the
// right the player's total of that kind then (as a basket has its score) over the clock. The labels
// have one width, so the photos line up.
function LineRow({ play, kind, prevPlay, homeTeam, headshotMap, idMap, statsSnap }) {
  const { text, by } =
    kind === "rebound"
      ? rebound(play)
      : { text: buildTitle(play.description, getLeadCtx(play, prevPlay, homeTeam)).t, by: play.player_name };
  const count = countText(kind, play, by, statsSnap);
  const tl = play.team ? getLogoUrl(play.team) : null;
  return (
    <div className="flex items-center gap-2.5 py-2">
      <span className={`t-label shrink-0 rounded-md py-0.5 feed-label feed-label-${kind}`}>{KIND_WORD[kind]}</span>
      <FeedPhoto headshot={findByName(by, headshotMap)} logo={tl} size="sm" />
      <span className="t-small text-text-2 flex-1 min-w-0">
        {text}
        {by && (
          <> <span className="text-text-3 whitespace-nowrap"><FeedName name={by} ids={idMap} inText>{abbr(by)}</FeedName></span></>
        )}
      </span>
      <span className="shrink-0 text-right">
        {count && <span className="block t-small tnum text-text-1" style={{ fontWeight: 600 }}>{count}</span>}
        <span className="block t-label tnum text-text-3">{periodLabel(play.quarter)} {play.clock ?? ""}</span>
      </span>
    </div>
  );
}

function FeedPhoto({ headshot, logo, size }) {
  const box = size === "lg" ? "h-11 w-11" : "h-7 w-7";
  return (
    <div className={`${box} shrink-0 rounded-md overflow-hidden bg-surface-2 border border-border`}>
      {headshot ? (
        <img src={headshot} alt="" width={48} height={48} loading="lazy" className="w-full h-full object-cover" />
      ) : logo ? (
        <img src={logo} alt="" width={48} height={48} loading="lazy" className={`w-full h-full object-contain ${size === "lg" ? "p-2" : "p-1"}`} />
      ) : null}
    </div>
  );
}

// Substitutions, jump balls, reviews: what happened, in a quiet line. Several substitutions of one
// team at one moment are one line.
function QuietRow({ plays, idMap }) {
  const [play] = plays;
  const tl = play.team ? getLogoUrl(play.team) : null;
  const subs = plays.map((p) => (p.description || "").match(SUBSTITUTION));
  return (
    <div className="flex items-center gap-3 py-2">
      {tl && <img src={tl} alt="" width={20} height={20} className="h-5 w-5 shrink-0" />}
      <span className="t-small text-text-3">
        {subs.length > 1 ? (
          <>
            {subs.length} substitutions:{" "}
            {subs.map((s, i) => (
              <span key={s[1] + i}>
                {i > 0 && ", "}
                <FeedName name={s[1]} ids={idMap} inText>{s[1]}</FeedName>
              </span>
            ))}{" "}
            in
          </>
        ) : subs[0] ? (
          <>
            <FeedName name={subs[0][1]} ids={idMap} inText>{subs[0][1]}</FeedName> in for{" "}
            <FeedName name={subs[0][2]} ids={idMap} inText>{subs[0][2]}</FeedName>
          </>
        ) : (
          play.description
        )}
      </span>
    </div>
  );
}

// The plays of one row: one play, or several substitutions of one team at one moment.
export function feedRows(plays) {
  const rows = [];
  for (const play of plays) {
    const last = rows[rows.length - 1];
    const first = last?.[0];
    const same =
      first && playKind(play) === "sub" && playKind(first) === "sub" &&
      first.team === play.team && first.quarter === play.quarter && first.clock === play.clock;
    if (same) last.push(play);
    else rows.push([play]);
  }
  return rows;
}

function PlayRow({ plays, fresh, ...rest }) {
  const [play] = plays;
  const kind = playKind(play);
  const row = fresh ? "px-4 feed-new" : "px-4";
  if (kind === "made") {
    return (
      <div data-testid="feed-made" className={`${row} feed-wash`} style={play.team ? feedWash(play.team) ?? undefined : undefined}>
        <BasketRow play={play} {...rest} />
      </div>
    );
  }
  if (KIND_WORD[kind]) {
    return (
      <div data-testid="feed-line" className={row}>
        <LineRow play={play} kind={kind} {...rest} />
      </div>
    );
  }
  return (
    <div data-testid="feed-quiet" className={row}>
      <QuietRow plays={plays} idMap={rest.idMap} />
    </div>
  );
}

/* --- Timeout --- */

function TimeoutDivider({ play }) {
  const tl = play.team ? getLogoUrl(play.team) : null;
  return (
    <div className="flex items-center justify-center gap-3 py-3 px-4">
      <span className="flex-1 h-px bg-border" />
      {tl && <img src={tl} alt="" width={16} height={16} className="h-4 w-4" />}
      <span className="t-label text-text-3">Timeout</span>
      <span className="flex-1 h-px bg-border" />
    </div>
  );
}

/* --- Live Feed --- */

// What the feed says when it has no plays. "Waiting for tip-off" is only for a game that
// hasn't started; a final game with no stored plays says so plainly.
export function feedEmptyText(status, connected) {
  if (status === "scheduled") return "Waiting for tip-off.";
  if (status === "final") return "Play-by-play isn't available for this game.";
  return connected ? "No plays yet." : "Connecting.";
}

export function LiveFeed({ gameId, status = "scheduled", homeTeam, awayTeam, plays: playsProp, connected: connectedProp, boxData: boxDataProp }) {
  // When the parent passes them (GameDetailPage), use them directly - no second WS connection
  const internal = useGameFeed(playsProp ? null : gameId, playsProp ? "scheduled" : status);
  const plays = playsProp || internal.plays;
  const connected = connectedProp !== undefined ? connectedProp : internal.connected;
  const error = playsProp ? null : internal.error;

  const feedRef = useRef(null);
  const { freshId, unseen, announced, arrivedAt, onScroll, showNew } = useNewPlays(plays, feedRef);

  const snapshots = useMemo(() => runningStats(plays), [plays]);

  // Build headshot map from the boxData passed in, or fetch if standalone
  const [headshotMap, setHeadshotMap] = useState({});
  const [idMap, setIdMap] = useState({});
  useEffect(() => {
    const index = (data) => {
      setHeadshotMap(buildHeadshotMap(data));
      setIdMap(buildIdMap(data));
    };
    if (boxDataProp) {
      index(boxDataProp);
    } else if (gameId && !playsProp && hasStarted(status)) {
      fetchBoxScore(gameId).then((data) => {
        if (data) index(data);
      }).catch(() => {});
    }
  }, [gameId, boxDataProp, playsProp, status]);

  // When the last play came: seen arriving, or (on opening the page) when it was stored.
  const playing = status === "live" || status === "halftime";
  const stored = plays[0]?.created_at ? Date.parse(plays[0].created_at) : null;
  const lastPlayAt = arrivedAt ?? stored;
  const seconds = useSecondsSince(lastPlayAt ?? 0, playing && lastPlayAt !== null);

  if (error) {
    return (
      <PageState
        kind="error"
        title="Couldn't load the feed."
        message={error}
        onRetry={() => { fetchPlays(gameId).catch(() => {}); }}
      />
    );
  }

  const title = status === "final" ? "Recap" : status === "scheduled" ? "Feed" : "Live feed";

  return (
    <Card>
      <div className="flex items-center justify-between mb-3 pb-3 border-b border-border">
        <div className="flex items-center gap-2">
          <span className="t-section text-text-1">{title}</span>
          {plays.length > 0 && (
            <span className="t-small tnum text-text-3">
              {plays.length} {plays.length === 1 ? "play" : "plays"}
            </span>
          )}
        </div>
        {playing && lastPlayAt !== null && (
          <span className="t-label tnum text-text-3 ml-auto mr-2">{agoText(seconds)}</span>
        )}
        {status !== "final" && status !== "scheduled" && (
          connected ? <Badge variant="live" dot>Live</Badge> : <Badge variant="neutral">Reconnecting</Badge>
        )}
      </div>

      {/* Feed - plays already sorted newest-first from hook */}
      {plays.length === 0 ? (
        <p className="py-16 text-center t-small text-text-3">
          {feedEmptyText(status, connected)}
        </p>
      ) : (
        <div className="relative -mx-4">
          <div data-testid="feed-announce" aria-live="polite" className="sr-only">{announced}</div>
          {unseen > 0 && (
            <div className="absolute top-2 inset-x-0 z-10 flex justify-center pointer-events-none">
              <button
                type="button"
                onClick={showNew}
                className="pointer-events-auto t-small rounded-lg bg-accent-fill text-accent-ink px-4 py-1.5 shadow-card"
                style={{ fontWeight: 600 }}
              >
                {newPlays(unseen)}
              </button>
            </div>
          )}
          <KeepPlace listRef={feedRef}>
            <div
              ref={feedRef}
              data-testid="feed-list"
              onScroll={onScroll}
              className="feed-list overflow-y-auto max-h-[calc(100vh-260px)] divide-y divide-border"
            >
              {feedRows(plays).map((group, i, groups) => {
                const [play] = group;
                const desc = (play.description ?? "").toLowerCase();
                if (desc.includes("timeout") && !desc.includes("shot clock")) {
                  return <TimeoutDivider key={play.id} play={play} />;
                }
                const before = groups[i + 1]?.[0] ?? null;
                return (
                  <PlayRow
                    key={play.id}
                    plays={group}
                    fresh={group.some((p) => p.id === freshId)}
                    prevPlay={before}
                    homeTeam={homeTeam || ""}
                    statsSnap={snapshots.get(play.id)}
                    headshotMap={headshotMap}
                    idMap={idMap}
                  />
                );
              })}
            </div>
          </KeepPlace>
        </div>
      )}
    </Card>
  );
}
