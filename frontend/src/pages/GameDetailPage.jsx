import { useState, useEffect } from 'react';
import { useParams, Link } from 'react-router-dom';
import { fetchGame, fetchStandings, buildStandingsLookup } from '@/services/api';
import { LiveFeed } from '@/components/sport/LiveFeed';
import { BoxScore, FullBoxScore } from '@/components/sport/BoxScore';
import { Card, Badge, PageState, TeamMark, SectionHeader } from '@/components/ui';
import { getLogoUrl, teamWash } from '@/utils/teamColors';
import { useTheme } from '@/context/ThemeContext';
import { usePolling } from '@/hooks/usePolling';
import { useGameFeed } from '@/hooks/useGameFeed';
import { useFormatTime } from '@/utils/formatTime';
import { ChevronLeft } from 'lucide-react';
import { seedBadge, recordLine, periodLabel } from '@/lib/gameMath';
import { formatLongDay, todayET } from '@/lib/et';
import { usePageMeta } from '@/hooks/usePageMeta';

/* --- Scheduled -> live --- */

// How long before tip-off a scheduled game's page starts checking for the switch to live.
export const PRE_TIP_WINDOW_MS = 30 * 60 * 1000;

/**
 * For a scheduled game: 0 when the page should poll for the switch to live now (tip-off
 * is within PRE_TIP_WINDOW_MS, or has passed), else the ms until that window opens.
 * null when there is nothing to wait for (not scheduled, or no tip-off time).
 */
export function tipOffPollDelay(game, nowMs) {
  if (game?.status !== 'scheduled' || !game.start_time) return null;
  const tip = Date.parse(game.start_time);
  if (Number.isNaN(tip)) return null;
  return Math.max(0, tip - PRE_TIP_WINDOW_MS - nowMs);
}

// True once a scheduled game is near (or past) tip-off. A game opened hours early flips
// at the right moment through one timer, with no reload.
function useNearTipOff(game) {
  const [near, setNear] = useState(false);
  const status = game?.status;
  const start = game?.start_time;
  useEffect(() => {
    const delay = tipOffPollDelay({ status, start_time: start }, Date.now());
    if (delay === null) {
      setNear(false);
      return undefined;
    }
    if (delay === 0) {
      setNear(true);
      return undefined;
    }
    setNear(false);
    // setTimeout can't wait longer than 2^31-1 ms (~24.8 days); a tip-off that far out
    // gets no timer (the page will have been reloaded long before).
    if (delay > 2 ** 31 - 1) return undefined;
    const id = setTimeout(() => setNear(true), delay);
    return () => clearTimeout(id);
  }, [status, start]);
  return near;
}

/* --- Team Header (inside Scoreboard) --- */

// The full team name, only when the API sent one that differs from the abbreviation
// (the TeamMark already shows the abbreviation; never render the same string twice).
export function teamNameLine(fullName, abbrev) {
  return fullName && fullName !== abbrev ? fullName : null;
}

function TeamHeader({ name, abbrev, score, isWinner, isAway, standing, standingsMeta, fallbackRecord, showScore = true }) {
  const logoUrl = getLogoUrl(abbrev);
  // Same seed badge and record line as GameCard (lib/gameMath), so a team shows one
  // badge everywhere.
  const badge = seedBadge(standing, standingsMeta.isPrev);
  const record = standing
    ? recordLine(standing, standingsMeta.seasonLabel, standingsMeta.isPrev)
    : fallbackRecord;
  const nameLine = teamNameLine(name, abbrev);

  return (
    <div className={`flex flex-col gap-1.5 min-w-0 ${isAway ? '' : 'items-end text-right'}`}>
      {/* Row 1: logo+abbrev and score - the two things that must never crowd each other.
          On a phone the display-size score sits under the mark; from sm up, beside it. */}
      <div className={`flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1 sm:gap-4 w-full min-w-0 ${isAway ? 'items-start' : 'items-end sm:flex-row-reverse'}`}>
        <Link to={`/team/${abbrev}`} className="shrink-0">
          <TeamMark abbrev={abbrev} logoUrl={logoUrl} size="lg" />
        </Link>

        {showScore && (
          <span className="relative shrink-0">
            <span className={`t-score t-score-display tnum ${isWinner ? 'text-text-1' : 'text-text-3'}`}>{score}</span>
            {isWinner && (
              <span className="absolute -right-2 -top-1 h-2 w-2 rounded-sm bg-live animate-ping" aria-hidden="true" />
            )}
          </span>
        )}
      </div>

      {/* Row 2: seed, full name (sm+) and record - never competes with the score for width */}
      <div className={`flex flex-col gap-1 min-w-0 ${isAway ? '' : 'items-end'}`}>
        {badge && (
          <span className="hidden sm:inline-flex">
            <Badge
              variant={badge.variant}
              title={badge.prev ? `${standingsMeta.seasonLabel} seeding` : undefined}
            >
              {badge.text}
            </Badge>
          </span>
        )}
        {nameLine && <p className="hidden sm:block t-small text-text-2 truncate max-w-[160px]">{nameLine}</p>}
        {/* text-2, not text-3: it sits on the team wash (teamWash keeps text-2 at AA). */}
        {record && <p className="t-small tnum text-text-2 whitespace-nowrap">{record}</p>}
      </div>
    </div>
  );
}

/* --- Scoreboard Header --- */

// "Sat, Oct 3 · 7:00 PM": the ET calendar day of tip-off, then the time in the same
// format GameCard uses (useFormatTime). No start time means nothing to show but "TBD".
export function tipOffLabel(startTime, fmt) {
  if (!startTime) return 'TBD';
  return `${formatLongDay(todayET(new Date(startTime)))} · ${fmt(startTime)}`;
}

function ScoreboardHeader({ game, standings, standingsMeta }) {
  const fmt = useFormatTime();
  const isFinal = game.status === 'final';
  const isLive = game.status === 'live' || game.status === 'halftime';
  // Before tip-off there is no score yet: show the tip-off date and time, never "0 0".
  const isScheduled = !isFinal && !isLive;
  const awayWin = isFinal && game.away_score > game.home_score;
  const homeWin = isFinal && game.home_score > game.away_score;


  // Each team's primary washes in from its own side, from utils/teamColors.js.
  const awayWash = teamWash(game.away_team);
  const homeWash = teamWash(game.home_team);
  const washVars = {
    ...(awayWash && { '--wash-away': awayWash.color, '--wash-away-strength': awayWash.strength }),
    ...(homeWash && { '--wash-home': homeWash.color, '--wash-home-strength': homeWash.strength }),
  };

  // The status sits in a centered pill: tip-off day and time (ET) before the game, the
  // period and clock while it's live, "Final" after.
  const status = (
    <div className="col-span-2 sm:col-span-1 order-first sm:order-none flex justify-center">
      <div className="inline-flex items-center gap-2 rounded-md border border-border bg-surface-2 px-4 py-2">
        {isLive ? (
          <>
            <Badge variant="live" dot>
              {game.status === 'halftime' ? 'Halftime' : periodLabel(game.quarter) || 'Live'}
            </Badge>
            {/* Only the clock the API sent: no made-up 12:00 when it has none. */}
            {game.clock && <span className="t-section tnum text-text-1">{game.clock}</span>}
          </>
        ) : isFinal ? (
          <span className="t-label text-text-2">Final</span>
        ) : (
          <span className="t-small tnum text-text-1 whitespace-nowrap" data-testid="tip-off">
            {tipOffLabel(game.start_time, fmt)}
          </span>
        )}
      </div>
    </div>
  );

  return (
    <Card className="team-wash mb-4 sm:mb-6 sm:p-8" style={washVars} data-testid="scoreboard-header">
      <div className="grid grid-cols-2 sm:grid-cols-[1fr_auto_1fr] gap-4 sm:gap-8 items-center">
        <TeamHeader
          name={game.away_team_full}
          abbrev={game.away_team}
          score={game.away_score}
          standing={standings[game.away_team]}
          standingsMeta={standingsMeta}
          fallbackRecord={game.away_record}
          isWinner={awayWin}
          isAway
          showScore={!isScheduled}
        />
        {status}
        <TeamHeader
          name={game.home_team_full}
          abbrev={game.home_team}
          score={game.home_score}
          standing={standings[game.home_team]}
          standingsMeta={standingsMeta}
          fallbackRecord={game.home_record}
          isWinner={homeWin}
          isAway={false}
          showScore={!isScheduled}
        />
      </div>

      <p className="mt-4 sm:mt-6 text-center t-small text-text-2">{game.venue || 'NBA Arena'}</p>
    </Card>
  );
}

/* --- Main Page --- */

// Each game is a page of its own (the key): moving to another game starts fresh, so an
// answer still on its way for the game before cannot land on the one now on screen.
export default function GameDetailPage() {
  const { id } = useParams();
  return <GamePage key={id} id={id} />;
}

function GamePage({ id }) {
  const [game, setGame] = useState(null);
  const matchup = game ? `${game.away_team} at ${game.home_team}` : 'Game';
  usePageMeta(matchup, game ? `Play by play and the box score for ${matchup}.` : 'Play by play and the box score.');
  const [standings, setStandings] = useState({});
  const [standingsMeta, setStandingsMeta] = useState({ seasonLabel: '', isPrev: false });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const { setArenaTheme } = useTheme();

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(false);
    Promise.all([
      fetchGame(id),
      fetchStandings().catch(() => null),
    ])
      .then(([gameData, standingsData]) => {
        if (!cancelled) {
          setGame(gameData);
          setStandings(buildStandingsLookup(standingsData));
          setStandingsMeta({
            seasonLabel: standingsData?.season_label || '',
            isPrev: !!standingsData?.is_previous_season,
          });
          setArenaTheme(gameData.home_team);
        }
      })
      .catch(() => { if (!cancelled) setError(true); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; setArenaTheme(null); };
  }, [id, setArenaTheme, reloadKey]);

  const { plays, connected, gameUpdate, boxData } = useGameFeed(id, game?.status);

  useEffect(() => {
    if (gameUpdate && game) {
      setGame(prev => ({
        ...prev,
        home_score: gameUpdate.home_score ?? prev.home_score,
        away_score: gameUpdate.away_score ?? prev.away_score,
        status: gameUpdate.status ?? prev.status,
        quarter: gameUpdate.quarter ?? prev.quarter,
        clock: gameUpdate.clock ?? prev.clock,
      }));
    }
  }, [gameUpdate]);

  const isLive = game?.status === 'live' || game?.status === 'halftime';
  // A scheduled game polls too once tip-off is near, so the page flips to live (and
  // useGameFeed opens the live feed) without a reload.
  const nearTipOff = useNearTipOff(game);
  usePolling(() => {
    fetchGame(id).then(data => {
      setGame(prev => ({ ...prev, ...data }));
    }).catch(() => {});
  }, { enabled: isLive || nearTipOff, intervalOverride: 15 });

  if (loading) {
    return (
      <div className="max-w-[1800px] mx-auto px-4 sm:px-6 lg:px-8 xl:px-12 pt-8">
        <PageState kind="loading" />
      </div>
    );
  }

  if (error || !game) {
    return (
      <div className="max-w-[1800px] mx-auto px-4 sm:px-6 lg:px-8 xl:px-12 pt-8">
        <PageState
          kind="error"
          title="Couldn't load this game."
          onRetry={() => setReloadKey((k) => k + 1)}
          action={
            <Link to="/scoreboard" className="t-small text-accent hover:text-accent-hover">
              Back to scores
            </Link>
          }
        />
      </div>
    );
  }

  return (
    <div className="pb-24 sm:pb-20 max-w-[1800px] mx-auto px-4 sm:px-6 lg:px-8 xl:px-12">
      <h1 className="sr-only">{game.away_team} vs {game.home_team} - Game details</h1>

      {/* Back link */}
      <div className="mb-3 sm:mb-4 lg:mb-6">
        <Link
          to="/scoreboard"
          className="inline-flex items-center gap-1 t-label text-text-3 hover:text-text-1 transition-colors"
        >
          <ChevronLeft className="h-4 w-4" /> Back to scores
        </Link>
      </div>

      {/* Scoreboard Header */}
      <ScoreboardHeader game={game} standings={standings} standingsMeta={standingsMeta} />


      {/* 3-column layout: Away | Feed | Home */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 sm:gap-5 lg:gap-6 mt-4 sm:mt-5 lg:mt-6 items-start">
        {/* LEFT: Away Team On Court */}
        <div className="lg:col-span-3 hidden lg:block">
          <BoxScore gameId={game.id} homeTeam={game.home_team} awayTeam={game.away_team} status={game.status} side="away" plays={plays} boxData={boxData} />
        </div>

        {/* CENTER: Live Feed */}
        <div className="lg:col-span-6">
          <LiveFeed gameId={game.id} status={game.status} homeTeam={game.home_team} awayTeam={game.away_team} plays={plays} connected={connected} boxData={boxData} />
        </div>

        {/* RIGHT: Home Team On Court */}
        <div className="lg:col-span-3 hidden lg:block">
          <BoxScore gameId={game.id} homeTeam={game.home_team} awayTeam={game.away_team} status={game.status} side="home" plays={plays} boxData={boxData} />
        </div>
      </div>

      {/* Mobile: Both Teams (On Court) */}
      <div className="lg:hidden mt-4 sm:mt-5 lg:mt-6">
        <BoxScore gameId={game.id} homeTeam={game.home_team} awayTeam={game.away_team} status={game.status} plays={plays} boxData={boxData} />
      </div>

      {/* Full Box Score */}
      <div className="mt-6 sm:mt-8 lg:mt-10">
        <SectionHeader title="Full box score" />
        <FullBoxScore
          gameId={game.id}
          homeTeam={game.home_team}
          awayTeam={game.away_team}
          status={game.status}
          periods={game.quarter}
          boxData={boxData}
        />
      </div>
    </div>
  );
}
