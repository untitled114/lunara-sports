"""Pydantic request/response schemas for the Play-by-Play API."""

from __future__ import annotations

from datetime import date as _date
from datetime import datetime

from pydantic import BaseModel, Field

# Games


class GameResponse(BaseModel):
    id: str
    home_team: str
    away_team: str
    home_score: int
    away_score: int
    status: str = Field(description="scheduled | live | halftime | final")
    quarter: int | None = None
    clock: str | None = None
    start_time: datetime
    venue: str | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class NextGameResponse(BaseModel):
    """A field named `date` shadows the `date` type during pydantic's annotation
    resolution (pydantic v2 + `from __future__ import annotations`), so the type is
    imported under an alias here; the field name and wire format are unaffected."""

    date: _date | None = None


# Plays


class PlayResponse(BaseModel):
    id: int
    game_id: str
    sequence_number: int
    quarter: int
    clock: str | None = None
    event_type: str | None = None
    description: str | None = None
    team: str | None = None
    player_name: str | None = None
    home_score: int | None = None
    away_score: int | None = None
    espn_play_id: str | None = None  # ESPN's id for the play
    # Position in ESPN's play list (the game's time order); None on rows written before it.
    espn_order: int | None = None
    scoring_play: bool | None = None
    score_value: int | None = None  # points the play scored
    created_at: datetime | None = None
    updated_at: datetime | None = None  # when the play was last corrected

    model_config = {"from_attributes": True}


# Predictions


class PredictionCreate(BaseModel):
    game_id: str
    prediction_type: str = Field(description="winner | total_points | quarter_winner")
    prediction_value: str


class PredictionResponse(BaseModel):
    id: str
    user_id: str
    game_id: str
    prediction_type: str | None = None
    prediction_value: str
    is_correct: bool | None = None
    points_awarded: int | None = None
    created_at: datetime | None = None

    model_config = {"from_attributes": True}

    @classmethod
    def from_orm_prediction(cls, p):
        return cls(
            id=str(p.id),
            user_id=str(p.user_id),
            game_id=p.game_id,
            prediction_type=p.prediction_type,
            prediction_value=p.prediction_value,
            is_correct=p.is_correct,
            points_awarded=p.points_awarded,
            created_at=p.created_at,
        )


# Reactions


class ReactionCreate(BaseModel):
    emoji: str = Field(max_length=10)


class ReactionResponse(BaseModel):
    id: int
    user_id: str
    play_id: int
    emoji: str
    created_at: datetime | None = None

    model_config = {"from_attributes": True}

    @classmethod
    def from_orm_reaction(cls, r):
        return cls(
            id=r.id,
            user_id=str(r.user_id),
            play_id=r.play_id,
            emoji=r.emoji,
            created_at=r.created_at,
        )


class ReactionCount(BaseModel):
    emoji: str
    count: int


# Comments


class CommentCreate(BaseModel):
    body: str = Field(min_length=1, max_length=2000)
    play_id: int | None = None


class CommentResponse(BaseModel):
    id: int
    user_id: str
    game_id: str
    play_id: int | None = None
    body: str
    created_at: datetime | None = None

    model_config = {"from_attributes": True}

    @classmethod
    def from_orm_comment(cls, c):
        return cls(
            id=c.id,
            user_id=str(c.user_id),
            game_id=c.game_id,
            play_id=c.play_id,
            body=c.body,
            created_at=c.created_at,
        )


# Leaderboard


class LeaderboardEntry(BaseModel):
    user_id: str
    username: str
    total_points: int
    correct_predictions: int
    total_predictions: int
    streak: int
    rank: int | None = None

    model_config = {"from_attributes": True}


# Standings


class StandingsTeam(BaseModel):
    rank: int
    name: str
    abbrev: str
    w: int
    l: int
    pct: str
    gb: str
    conf: str = ""
    home: str = ""
    road: str = ""
    l10: str = ""
    strk: str = ""
    logo_url: str = ""
    seed: int | None = None


class StandingsResponse(BaseModel):
    eastern: list[StandingsTeam]
    western: list[StandingsTeam]
    season: str = ""
    season_label: str = ""
    is_previous_season: bool = False


# Teams


class TeamListItem(BaseModel):
    name: str
    abbrev: str
    conference: str | None = None
    division: str | None = None
    logo_url: str = ""
    last_game: str = ""


class RosterPlayer(BaseModel):
    id: str = ""
    jersey: str = ""
    name: str
    position: str = ""
    height: str = ""
    weight: str = ""
    age: int | None = None
    experience: str = ""
    college: str = ""
    headshot_url: str = ""


class TeamScheduleGame(BaseModel):
    game_id: str
    date: str  # the Eastern day, same as ``day`` (kept for older clients)
    opponent: str
    home_away: str = ""
    result: str = ""
    status: str = ""  # Scheduled, Live, Halftime or Final
    score: str = ""
    start: str = ""  # tip time, ISO 8601 with the Eastern offset
    day: str = ""  # e.g. "Wed, Nov 25" (Eastern)
    tip: str = ""  # e.g. "7:30 PM" (Eastern)


class TeamPlayerStats(BaseModel):
    player: str
    gp: int = 0
    mpg: float = 0.0
    ppg: float = 0.0
    rpg: float = 0.0
    apg: float = 0.0
    spg: float = 0.0
    bpg: float = 0.0
    fg_pct: str = ""
    three_pct: str = ""


class TeamDetailResponse(BaseModel):
    name: str
    abbrev: str
    city: str = ""
    venue: str = ""
    record: str = ""
    conference: str = ""
    division: str = ""
    color: str = "#3b82f6"
    logo_url: str = ""


# Players


class PlayerListItem(BaseModel):
    id: str = ""
    name: str
    jersey: str = ""
    position: str = ""
    height: str = ""
    weight: str = ""
    team: str = ""
    team_abbrev: str = ""
    headshot_url: str = ""


class PlayerSeasonStats(BaseModel):
    ppg: str = "0.0"
    rpg: str = "0.0"
    apg: str = "0.0"
    spg: str = "0.0"
    bpg: str = "0.0"
    fg_pct: str = "0.0%"
    three_pct: str = "0.0%"
    ft_pct: str = "0.0%"
    gp: int = 0
    # ESPN's full per-game line for the same season; "" when ESPN doesn't give it
    season: str = ""  # e.g. "2026-27"
    gs: int | None = None  # games started
    mpg: str = ""
    fg: str = ""  # made-attempted per game, e.g. "11.5-25.0"
    three: str = ""
    ft: str = ""
    orpg: str = ""
    drpg: str = ""
    tovpg: str = ""
    pfpg: str = ""
    double_doubles: int | None = None
    triple_doubles: int | None = None


# Stats


class StatLeader(BaseModel):
    rank: int
    player: str
    player_id: str = ""
    team: str = ""
    position: str | None = None
    value: str = ""
    gp: int | None = None
    headshot_url: str = ""


class PlayerTableRow(BaseModel):
    player_id: str
    player: str
    team: str = ""
    team_name: str = ""
    position: str | None = None
    age: int | None = None
    jersey: str | None = None
    gp: int | None = None
    min: str = ""
    pts: str = ""
    reb: str = ""
    ast: str = ""
    threes: str = ""
    stl: str = ""
    blk: str = ""
    fg_pct: str = ""
    three_pct: str = ""
    ft_pct: str = ""
    headshot_url: str = ""


class PlayerTableResponse(BaseModel):
    """One page of the Players table after search, filters and sort."""

    season_label: str = ""
    total: int = 0
    page: int = 1
    per_page: int = 25
    sort: str = "pts"
    dir: str = "desc"
    rows: list[PlayerTableRow] = Field(default_factory=list)


class CategoryLeadersResponse(BaseModel):
    """One category's qualified leaders after the Stats page's filters: `qualified` is how many
    players qualify league-wide (ESPN's count), `matching` how many of them pass the filters."""

    category: str
    season_label: str = ""
    is_previous_season: bool = False
    qualified: int = 0
    matching: int = 0
    rows: list[StatLeader] = Field(default_factory=list)


class StatLeadersResponse(BaseModel):
    categories: dict[str, list[StatLeader]]
    # The season the leaders are from, read from ESPN's payload (e.g.
    # "2025-26 regular season"); "" when ESPN doesn't say.
    season_label: str = ""
    # True before this season's first regular-season game: the leaders are last
    # season's (the same decision as the standings fallback).
    is_previous_season: bool = False
    # Players with stats in the season the leaders are from (ESPN's total); None if unknown.
    player_count: int | None = None


class TeamStatsRow(BaseModel):
    """One team's per-game regular-season numbers, ranked by point differential."""

    rank: int
    team: str
    abbrev: str = ""
    record: str = ""
    games: int = 0
    ppg: str = ""  # points per game
    opp_ppg: str = ""  # opponents' points per game
    diff: str = ""  # point differential per game
    fg_pct: str = ""
    three_pct: str = ""
    ft_pct: str = ""
    rpg: str = ""
    apg: str = ""
    spg: str = ""
    bpg: str = ""
    tov: str = ""


# Box Score


class BoxScorePlayer(BaseModel):
    name: str
    position: str = ""
    minutes: str = ""
    points: int = 0
    rebounds: int = 0
    assists: int = 0
    steals: int = 0
    blocks: int = 0
    turnovers: int = 0
    fouls: int = 0
    fg: str = ""
    three_pt: str = ""
    ft: str = ""
    plus_minus: str = ""
    starter: bool = False
    did_not_play: bool = False  # ESPN's didNotPlay: listed on the box, never on the floor
    headshot_url: str = ""
    jersey: str = ""


class BoxScoreTeam(BaseModel):
    team: str
    abbrev: str = ""
    players: list[BoxScorePlayer]
    totals: dict = {}


class BoxScoreResponse(BaseModel):
    home: BoxScoreTeam
    away: BoxScoreTeam
    game_id: str = ""


# Enhanced Game


# Health


class HealthResponse(BaseModel):
    status: str
    postgres: bool
    redis: bool
