"""Plays from ESPN's push service, next to the poll.

Keeps a copy of every live game and stores its new and changed plays (``on``), or only measures
how far ahead of the poll they come (``shadow``). The poll keeps running: while a game's copy is
trusted it leaves the plays the copy has to it (``accepts``), and stores every play the push still
lacks after ``LATE_SECONDS``. Once a copy is not trusted the push stores nothing and the poll is
as before, and after it is trusted again the push stores everything it has (it forgets what it
reported, so a short loss leaves nothing older behind).

A copy is not trusted when there is none, when nothing at all arrived for ``SILENCE_SECONDS``, when
a play of the poll is missing from it for ``SUSPECT_SECONDS``, or when a play both have differs for
``DIFFER_SECONDS`` of the poll's time (for the rest of that game).

A play that leaves a trusted copy was taken back by ESPN: its row goes (only plays the push stored
itself), and the poll, whose list is older, does not store it again for ``BACK_SECONDS``. What the
poll lists (``listed``) is the evidence: a new checkpoint takes back only what the poll has dropped
too, and a play the poll still lists after ``BACK_SECONDS`` is put back and the copy is not trusted.
Many plays leaving at once is no take-back: the copy is wrong.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import structlog

from src.config import Settings
from src.http.espn import EspnHttp
from src.push.document import GameDocument, PatchError
from src.push.plays import PushPlays
from src.sinks.base import EventSink

if TYPE_CHECKING:
    from src.push.fastcast import Fastcast

logger = structlog.get_logger(__name__)

PLAYS_TOPIC = "raw.plays"
SILENCE_SECONDS = 120  # nothing at all from the service for this long
LATE_SECONDS = 20  # a play the poll has and the push does not: the poll may store it
SUSPECT_SECONDS = 30  # ... and this long means the copy lost something
DIFFER_SECONDS = 240  # a play both sides have, with other fields, for this long
POLL_GAP_SECONDS = 10  # the poll asks about waiting plays every second: longer is it being away
ASK_SECONDS = 15  # between asking for a game's checkpoint again, doubling up to 2 minutes
ASK_MAX_SECONDS = 120
ASK_LIMIT = 8  # then this game is left to the poll
GONE_SECONDS = 30  # a stored play that a new checkpoint and the poll lack, this long: taken back
BACK_SECONDS = 120  # a play taken back, that the poll still lists after this long, is the poll's
TAKE_BACK_LIMIT = 5  # more plays than this leaving at once is a wrong copy (recorded: 1 at a time)
SETTLED_SECONDS = 60  # a copy this old has shown its checkpoint was good
TICK_SECONDS = 5

# A play's stored fields in the order of ``PlayByPlayCollector._fingerprint``; the order ESPN lists
# it in (espn_order) is not compared: its push and its summary list some plays differently.
FIELDS = (
    "sequence_number",
    "quarter",
    "clock",
    "event_type",
    "description",
    "team",
    "player_name",
    "home_score",
    "away_score",
    "espn_order",
    "scoring_play",
    "score_value",
)
COMPARED = tuple(i for i, f in enumerate(FIELDS) if f != "espn_order")


@dataclass
class _Game:
    plays: PushPlays
    document: GameDocument | None = None
    mid: int = -1
    since: float = 0.0  # when this copy began
    asked_at: float = float("-inf")
    asks: int = 0
    differs_for_good: bool = False
    pending: bool = False  # plays were not stored while the copy was not trusted
    baseline: set[str] | None = None  # plays in the first checkpoint: nothing to measure
    push_seen: dict[str, float] = field(default_factory=dict)
    poll_seen: dict[str, float] = field(default_factory=dict)
    missing: dict[str, float] = field(default_factory=dict)  # poll plays the push lacks
    poll_only: set[str] = field(default_factory=set)  # ... and a new checkpoint did not bring
    differs: dict[str, float] = field(default_factory=dict)
    held: set[str] = field(default_factory=set)  # plays this copy had, now or earlier
    absent: dict[str, float] = field(default_factory=dict)  # stored plays the copy lacks
    taken_back: dict[str, float] = field(default_factory=dict)
    retracted: int = 0
    refuted: int = 0  # take-backs the poll proved wrong
    poll_lists: set[str] | None = None  # the plays in the poll's newest answer
    poll_heard: float = 0.0
    lost: int = 0
    untrusted_s: float = 0.0


class PushFeed:
    def __init__(
        self,
        fastcast: Fastcast,
        sink: EventSink,
        *,
        settings: Settings,
        http: EspnHttp,
        mode: str = "off",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fastcast = fastcast
        self._sink = sink
        self._settings = settings
        self._http = http
        self._mode = mode
        self._clock = clock
        self._live: set[str] = set()
        self._games: dict[str, _Game] = {}
        self._dirty = asyncio.Event()
        self._tasks: set[asyncio.Task] = set()

    # -- the games ---------------------------------------------------------------------------

    def set_live(self, games: set[str]) -> None:
        # A game stays until it is finished: the final poll still asks about it.
        self._live = set(games) | set(self._games)
        for game in self._live:
            self._state(game)

    def document(self, game: str) -> GameDocument | None:
        state = self._games.get(game)
        return state.document if state else None

    def trusted(self, game: str) -> bool:
        state = self._games.get(game)
        return (
            state is not None
            and state.document is not None
            and not state.differs_for_good
            and self._fastcast.silence() <= SILENCE_SECONDS
            and not self._suspects(state)
        )

    def _suspects(self, state: _Game) -> list[str]:
        now = self._clock()
        return [p for p, since in state.missing.items() if now - since >= SUSPECT_SECONDS]

    def _state(self, game: str) -> _Game:
        if game not in self._games:
            state = _Game(PushPlays(game, self._settings, self._sink, self._http))
            state.asked_at = self._clock()  # the connection asks for its checkpoint by itself
            self._games[game] = state
        return self._games[game]

    # -- the poll asks whether it should store a play ----------------------------------------

    def accepts(self, game: str, play: dict) -> bool:
        """Whether the poll should store this play: not if the push has it, or may still send it.

        In shadow mode the same is worked out and measured, and the poll always stores.
        """
        wanted = self._wanted(game, play)
        return True if self._mode != "on" else wanted

    def _wanted(self, game: str, play: dict) -> bool:
        if game not in self._live:
            return True
        now, state, play_id = self._clock(), self._state(game), play["play_id"]
        state.poll_seen.setdefault(play_id, now)
        self._hear(state, now)
        if play_id in state.taken_back:
            if not state.differs_for_good and now - state.taken_back[play_id] < BACK_SECONDS:
                return False
            del state.taken_back[play_id]
            state.poll_only.add(play_id)
            if not state.differs_for_good:
                state.refuted += 1
                logger.warning("push.take_back_wrong", game_id=game, play_id=play_id)
                self._lost(game, "a play taken back is still listed")
        if play_id in state.poll_only:
            return True
        if play_id in state.push_seen:
            state.missing.pop(play_id, None)
            self._compare(state, play_id, play, now)
            return not self.trusted(game)
        waited = now - state.missing.setdefault(play_id, now)
        return waited >= LATE_SECONDS or not self.trusted(game)

    def listed(self, game: str, ids: set[str]) -> set[str]:
        """The plays in the poll's newest answer; gives those it should offer again although it
        stored them: the ones the push says ESPN took back."""
        if game not in self._live:
            return set()
        now, state = self._clock(), self._state(game)
        self._hear(state, now)
        state.poll_lists = ids
        state.missing = {p: since for p, since in state.missing.items() if p in ids}
        if state.document is not None and any(
            p in ids and now - since >= BACK_SECONDS for p, since in state.absent.items()
        ):
            self._lost(game, "a play of the poll is missing")
        return ids & state.taken_back.keys()

    @staticmethod
    def _hear(state: _Game, now: float) -> None:
        """The poll is there; while it was away, its time does not count as a difference."""
        away = now - state.poll_heard if state.poll_heard else 0.0
        if away > POLL_GAP_SECONDS:
            state.differs = {p: since + away for p, since in state.differs.items()}
        state.poll_heard = now

    @staticmethod
    def _compare(state: _Game, play_id: str, play: dict, now: float) -> None:
        mine = state.plays.fingerprints.get(play_id)
        if mine is None or all(mine[i] == play[FIELDS[i]] for i in COMPARED):
            state.differs.pop(play_id, None)
        else:
            state.differs.setdefault(play_id, now)

    # -- messages from the connection --------------------------------------------------------

    def on_checkpoint(self, game: str, mid: int, data: dict) -> None:
        if game not in self._live:
            return
        state = self._state(game)
        if state.differs_for_good:
            return
        if state.document is None or mid <= state.mid:  # another copy, not this one gone on
            state.held, state.absent = set(), {}
        state.document, state.mid, state.since = GameDocument(data), mid, self._clock()
        state.plays.forget()  # what it reported is another copy's: store this one whole
        ids = set(state.document.play_ids())
        if state.baseline is None:
            state.baseline = ids
        for play_id in list(state.missing):  # what the new copy brought, and what it did not
            if play_id not in ids:
                state.poll_only.add(play_id)
            del state.missing[play_id]
        self._report(game, state)

    def on_patch(self, game: str, mid: int, ops: list[dict]) -> None:
        if game not in self._live:
            return
        state = self._state(game)
        if state.document is None or mid <= state.mid:
            return  # nothing to apply it to yet, or the checkpoint already had it
        if mid != state.mid + 1:
            self._lost(game, "a message is missing")
            return
        state.mid = mid
        try:
            changed = state.document.apply(ops)
        except PatchError as exc:
            self._lost(game, f"a patch does not fit: {exc}")
            return
        if changed:
            self._report(game, state)

    def on_idle(self, game: str, mid: int) -> None:
        if game not in self._live:
            return
        state = self._state(game)
        if state.document is None or mid <= state.mid:
            return
        if mid != state.mid + 1:
            self._lost(game, "a message is missing")
            return
        state.mid = mid

    def on_game_drop(self, game: str, why: str) -> None:
        if game in self._live:
            self._lost(game, why)

    def on_drop(self) -> None:
        for state in self._games.values():
            self._forget_copy(state)

    # -- inside ------------------------------------------------------------------------------

    def _report(self, game: str, state: _Game) -> None:
        if state.document is None:
            return
        if self._mode == "on" and not self.trusted(game):
            state.pending = True  # the poll writes; what is here is stored once it is trusted
            return
        state.pending = False
        ids = set(state.document.play_ids())
        if sum(p in state.held for p in state.push_seen if p not in ids) > TAKE_BACK_LIMIT:
            self._lost(game, "many plays left the copy at once")
            return
        now = self._clock()
        plays = state.plays.changed(state.document)
        for play in plays:
            state.push_seen.setdefault(play["play_id"], now)
            state.missing.pop(play["play_id"], None)
            state.poll_only.discard(play["play_id"])
            if self._mode == "on":
                self._sink.produce(topic=PLAYS_TOPIC, key=game, value=play)
        if plays and self._mode == "on":
            self._dirty.set()
        self._take_back(game, state, ids)

    def _take_back(self, game: str, state: _Game, ids: set[str]) -> None:
        """Plays that left the copy, or that a new checkpoint and the poll have lacked for a while."""
        now = self._clock()
        polled = state.poll_lists is not None and now - state.poll_heard <= POLL_GAP_SECONDS
        state.held |= ids
        state.taken_back = {p: at for p, at in state.taken_back.items() if p not in ids}
        state.absent = {p: state.absent.get(p, now) for p in state.push_seen if p not in ids}
        back = [
            p
            for p, since in state.absent.items()
            if p in state.held
            or (polled and p not in state.poll_lists and now - since >= GONE_SECONDS)
        ]
        if not back:
            return
        for play_id in back:
            del state.absent[play_id], state.push_seen[play_id]
            state.differs.pop(play_id, None)
            state.plays.drop(play_id)
            state.taken_back[play_id] = now
        state.retracted += len(back)
        if self._mode == "on":
            logger.info("push.taken_back", game_id=game, plays=back)
            self._sink.retract(game, back)
            self._dirty.set()
        else:
            logger.info("push.would_take_back", game_id=game, plays=back)

    def _forget_copy(self, state: _Game) -> None:
        """No copy, and no memory of what it reported: the next one stores everything it has."""
        state.document, state.mid = None, -1
        state.plays.forget()
        state.pending = False

    def _lost(self, game: str, why: str) -> None:
        """The copy cannot be used: the poll works, and a new one is asked for (not too often)."""
        state = self._state(game)
        if state.document is not None:
            state.lost += 1
            logger.warning("push.copy_lost", game_id=game, why=why)
        self._forget_copy(state)
        self._ask(game, state)

    def _ask(self, game: str, state: _Game) -> None:
        now = self._clock()
        if state.asks >= ASK_LIMIT or not self._fastcast.connected:
            return  # (an ask that cannot be sent is not counted)
        wait = min(ASK_SECONDS * 2 ** max(state.asks - 1, 0), ASK_MAX_SECONDS)
        if state.asks and now - state.asked_at < wait:
            return
        state.asks += 1
        state.asked_at = now
        if state.asks == ASK_LIMIT:
            logger.warning("push.gave_up", game_id=game, asks=state.asks)
        task = asyncio.create_task(self._resync(game))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _resync(self, game: str) -> None:
        try:
            await self._fastcast.resync(game)
        except Exception as exc:
            logger.warning("push.resync_failed", game_id=game, error_class=type(exc).__name__)

    def tick(self) -> None:
        """Every few seconds: ask again for games without a copy, and look for a copy gone wrong."""
        now = self._clock()
        for game in self._live:
            state = self._state(game)
            if not self.trusted(game):
                state.untrusted_s += TICK_SECONDS
            if state.document is not None:
                if now - state.since >= SETTLED_SECONDS:
                    state.asks = 0
                if self._suspects(state):
                    self._lost(game, "a play of the poll is missing")
                elif worst := self._differs_long(state, now):
                    logger.warning("push.fields_differ", game_id=game, play_id=worst)
                    state.differs.clear()
                    if self._mode == "on":  # shadow only measures: the poll stays in charge
                        state.differs_for_good = True
                        self._forget_copy(state)
                elif state.pending or state.absent:
                    self._report(game, state)
            if state.document is None and not state.differs_for_good:
                self._ask(game, state)

    @staticmethod
    def _differs_long(state: _Game, now: float) -> str | None:
        """A play that differed for long enough, if the poll is there to say so."""
        if now - state.poll_heard > POLL_GAP_SECONDS:
            return None
        return next(
            (p for p, since in state.differs.items() if now - since >= DIFFER_SECONDS), None
        )

    async def flush_worker(self) -> None:
        """Write what was produced, soon after it was produced."""
        while True:
            await self._dirty.wait()
            self._dirty.clear()
            try:
                await self._sink.flush()
            except Exception as exc:
                logger.warning("push.flush_failed", error_class=type(exc).__name__)

    async def _ticker(self) -> None:
        while True:
            await asyncio.sleep(TICK_SECONDS)
            try:
                self.tick()
            except Exception as exc:
                logger.warning("push.tick_failed", error_class=type(exc).__name__)

    async def run(self) -> None:
        """Follow the live games until cancelled. A failure here must not reach the poll."""
        helpers = [asyncio.create_task(t) for t in (self.flush_worker(), self._ticker())]
        try:
            await self._fastcast.run(lambda: self._live, self)
        finally:
            for helper in helpers:
                helper.cancel()
            await asyncio.gather(*helpers, return_exceptions=True)
            await self._fastcast.aclose()

    # -- the report of a finished game -------------------------------------------------------

    def finish(self, game: str, poll_fields: dict[str, tuple]) -> dict | None:
        """Forget a finished game and say how the push compared with the poll.

        ``poll_fields``: the fields the poll last saw of each play (its collector's fingerprints).
        """
        state = self._games.pop(game, None)
        self._live.discard(game)
        if state is None:
            return None
        new = set(state.push_seen) - (state.baseline or set())
        both = new & set(state.poll_seen)
        leads = sorted(state.poll_seen[p] - state.push_seen[p] for p in both)
        mine = state.plays.fingerprints

        def at(share: float) -> float | None:
            return round(leads[min(int(len(leads) * share), len(leads) - 1)], 1) if leads else None

        report = {
            "both": len(both),
            "push_only": len(new - set(state.poll_seen)),
            "poll_only": len(set(state.poll_seen) - set(state.push_seen) - set(state.taken_back)),
            "taken_back": state.retracted,
            "taken_back_wrong": state.refuted
            + len((state.poll_lists or set()) & state.taken_back.keys()),
            "median_lead_s": round(statistics.median(leads), 1) if leads else None,
            "worst_lead_s": at(0.05),
            "best_lead_s": at(0.95),
            "copies_lost": state.lost,
            "untrusted_s": round(state.untrusted_s),
            "field_mismatches": sum(
                1
                for p, fields in poll_fields.items()
                if p in mine and any(mine[p][i] != fields[i] for i in COMPARED)
            ),
        }
        logger.info("push.shadow_game", game_id=game, **report)
        return report
