"""PostgresSink: ingestion writes games and plays straight to Postgres."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import asyncpg
import pytest

from src.sinks import postgres as postgres_module
from src.sinks.base import EventSink
from src.sinks.postgres import (
    PENDING_BACKLOG_THRESHOLD,
    UPSERT_GAME_SQL,
    UPSERT_PLAY_SQL,
    PostgresSink,
)

pytestmark = pytest.mark.asyncio


class FakeConn:
    def __init__(
        self,
        fail_on: set[str] | None = None,
        fk_rows: set[str] | None = None,
        data_error_rows: set[str] | None = None,
        fail_exc: Exception | None = None,
    ):
        self.calls: list[tuple[str, list]] = []
        self.single: list[tuple[str, tuple]] = []
        self.fail_on = fail_on or set()
        self.fk_rows = fk_rows or set()
        self.data_error_rows = data_error_rows or set()
        self.fail_exc = (
            fail_exc if fail_exc is not None else asyncpg.PostgresConnectionError("db down")
        )
        self.tx_entries = 0
        self.executemany_attempts = 0
        self.execute_attempts = 0

    async def executemany(self, sql, rows):
        self.executemany_attempts += 1
        if "games" in sql and "games" in self.fail_on:
            raise self.fail_exc
        if self.fk_rows and any(r[0] in self.fk_rows for r in rows):
            raise asyncpg.ForeignKeyViolationError("fk")
        if self.data_error_rows and any(r[0] in self.data_error_rows for r in rows):
            raise asyncpg.DataError("bad data")
        self.calls.append((sql, list(rows)))

    async def execute(self, sql, *args):
        self.execute_attempts += 1
        if args and args[0] in self.fk_rows:
            raise asyncpg.ForeignKeyViolationError("fk")
        if args and args[0] in self.data_error_rows:
            raise asyncpg.DataError("bad data")
        self.single.append((sql, args))

    def transaction(self):
        conn = self

        class _Tx:
            async def __aenter__(self):
                conn.tx_entries += 1
                return conn

            async def __aexit__(self, *exc):
                return False

        return _Tx()


class FakePool:
    def __init__(self, conn: FakeConn):
        self.conn = conn
        self.closed = False

    def acquire(self, timeout: float | None = None):
        conn = self.conn

        class _Acq:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *exc):
                return False

        return _Acq()

    async def close(self):
        self.closed = True


class _NullTx:
    """A transaction() context manager for hand-rolled Conn doubles below."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Acquire:
    """An acquire() context manager for hand-rolled Pool doubles below."""

    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False


class _LogSpy:
    """Stands in for src.sinks.postgres.logger to assert on emitted events."""

    def __init__(self):
        self.warnings: list[tuple[str, dict]] = []
        self.errors: list[tuple[str, dict]] = []

    def warning(self, event, **kw):
        self.warnings.append((event, kw))

    def error(self, event, **kw):
        self.errors.append((event, kw))


GAME = {
    "game_id": "401",
    "home_team": "BOS",
    "away_team": "NYK",
    "home_team_name": "Boston Celtics",
    "away_team_name": "New York Knicks",
    "home_score": 10,
    "away_score": 8,
    "status": "live",
    "status_detail": "1st 5:00",
    "quarter": 1,
    "clock": "5:00",
    "start_time": "2026-10-20T23:30:00Z",
    "venue": "TD Garden",
    "polled_at": "2026-10-20T23:35:00Z",
}
PLAY = {
    "game_id": "401",
    "play_id": "p1",
    "sequence_number": 7,
    "quarter": 1,
    "clock": "5:00",
    "event_type": "jump_shot",
    "event_text": "Pullup Jump Shot",
    "description": "X makes jumper",
    "team": "BOS",
    "player_name": "X",
    "home_score": 10,
    "away_score": 8,
    "scoring_play": True,
    "score_value": 2,
    "wallclock": None,
    "polled_at": "2026-10-20T23:35:00Z",
}


async def test_flush_upserts_games_before_plays():
    conn = FakeConn()
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.plays", "401", PLAY)
    sink.produce("raw.scoreboard", "401", GAME)
    await sink.flush()
    assert [c[0] for c in conn.calls] == [UPSERT_GAME_SQL, UPSERT_PLAY_SQL]
    game_row = conn.calls[0][1][0]
    assert game_row[0] == "401" and game_row[8] == datetime(
        2026, 10, 20, 23, 30, tzinfo=timezone.utc
    )
    play_row = conn.calls[1][1][0]
    assert play_row == (
        "401", "p1", 7, 1, "5:00", "jump_shot", "X makes jumper", "BOS", "X", 10, 8, None, True, 2
    )  # fmt: skip
    assert sink.pending == 0


async def test_upsert_game_sql_updates_live_fields_and_timestamp():
    assert "ON CONFLICT (id) DO UPDATE" in UPSERT_GAME_SQL
    for col in ("status", "home_score", "away_score", "quarter", "clock", "venue", "updated_at"):
        assert col in UPSERT_GAME_SQL
    # ESPN moves games: an existing game takes the new start time.
    assert "start_time = EXCLUDED.start_time" in UPSERT_GAME_SQL


async def test_play_upsert_is_keyed_on_the_espn_play_id():
    # Restarts resend every play; ESPN renumbers and corrects plays mid-game. The ESPN id
    # identifies a play, and a resend with nothing changed writes nothing.
    assert "ON CONFLICT (game_id, espn_play_id) DO UPDATE" in UPSERT_PLAY_SQL
    assert "IS DISTINCT FROM" in UPSERT_PLAY_SQL
    for col in ("sequence_number", "clock", "description", "home_score", "away_score"):
        assert f"{col} = EXCLUDED.{col}" in UPSERT_PLAY_SQL


async def test_play_row_carries_the_espn_play_id():
    conn = FakeConn()
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.plays", "401", PLAY)
    await sink.flush()
    play_rows = conn.calls[-1][1]
    assert play_rows[0][:3] == (PLAY["game_id"], "p1", 7)


async def test_long_event_type_is_passed_through_untruncated():
    # 45-char event types must reach the DB (migration 012 widens the column)
    conn = FakeConn()
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.plays", "401", {**PLAY, "event_type": "x" * 45})
    await sink.flush()
    assert conn.calls[0][1][0][5] == "x" * 45


async def test_four_letter_team_abbrev_is_passed_through_untruncated():
    # ESPN's Utah abbrev is "UTAH": migration 013 widens plays.team to VARCHAR(5)
    conn = FakeConn()
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", {**GAME, "home_team": "UTAH"})
    sink.produce("raw.plays", "401", {**PLAY, "team": "UTAH"})
    await sink.flush()
    assert conn.calls[0][1][0][1] == "UTAH"
    assert conn.calls[1][1][0][7] == "UTAH"
    assert sink.pending == 0


async def test_fk_violation_skips_only_the_bad_game():
    # an unknown team abbrev fails one row, not the batch
    conn = FakeConn(fk_rows={"999"})
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", GAME)
    sink.produce("raw.scoreboard", "999", {**GAME, "game_id": "999", "home_team": "ASW"})
    await sink.flush()
    written = [args[0] for _sql, args in conn.single]
    assert written == ["401"]
    assert sink.pending == 0


async def test_transient_db_error_keeps_buffer_for_next_flush():
    # nothing is lost on a transient failure
    conn = FakeConn(fail_on={"games"})
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", GAME)
    sink.produce("raw.plays", "401", PLAY)
    await sink.flush()
    assert sink.pending == 2
    conn.fail_on.clear()
    await sink.flush()
    assert sink.pending == 0 and len(conn.calls) == 2


async def test_unknown_topic_rejected():
    sink = PostgresSink("postgresql://x", pool=FakePool(FakeConn()))
    with pytest.raises(ValueError, match="unknown topic"):
        sink.produce("user.reactions", "k", {})


async def test_flush_with_nothing_pending_does_not_touch_db():
    conn = FakeConn()
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    await sink.flush()
    assert conn.calls == [] and conn.single == []


async def test_start_time_epoch_millis_and_missing_are_handled():
    conn = FakeConn()
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", {**GAME, "start_time": 1792539000000})
    await sink.flush()
    assert conn.calls[0][1][0][8] == datetime.fromtimestamp(1792539000, tz=timezone.utc)
    sink.produce("raw.scoreboard", "401", {**GAME, "start_time": None})
    await sink.flush()
    assert conn.calls[1][1][0][8].tzinfo is not None


async def test_connect_creates_pool_and_close_closes_it(monkeypatch):
    created = {}

    async def fake_create_pool(dsn, min_size, max_size, command_timeout):
        created["args"] = (dsn, min_size, max_size, command_timeout)
        return FakePool(FakeConn())

    monkeypatch.setattr(asyncpg, "create_pool", fake_create_pool)
    sink = PostgresSink("postgresql://u@h:5432/playbyplay")
    await sink.connect()
    assert created["args"] == ("postgresql://u@h:5432/playbyplay", 1, 4, 10)
    await sink.close()
    assert sink._pool.closed


async def test_flush_before_connect_raises():
    sink = PostgresSink("postgresql://x")
    sink.produce("raw.plays", "401", PLAY)
    with pytest.raises(RuntimeError, match="not connected"):
        await sink.flush()


async def test_postgres_sink_satisfies_the_event_sink_protocol_shape():
    # EventSink (sinks/base.py) is the structural contract collectors code
    # against; PostgresSink must provide the same member shape.
    assert {"produce", "retract", "flush", "close"} <= set(dir(EventSink))
    sink = PostgresSink("postgresql://x", pool=FakePool(FakeConn()))
    assert all(hasattr(sink, m) for m in ("produce", "retract", "flush", "close"))


# --- Transient-error classes and the row-by-row fallback's per-row
# transaction semantics. ---------------------


async def test_interface_error_keeps_buffer_for_next_flush():
    # InterfaceError (e.g. pool/connection torn down mid-flush) is transient
    conn = FakeConn(fail_on={"games"}, fail_exc=asyncpg.InterfaceError("connection is closed"))
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", GAME)
    await sink.flush()
    assert sink.pending == 1
    conn.fail_on.clear()
    await sink.flush()
    assert sink.pending == 0 and len(conn.calls) == 1


async def test_timeout_error_keeps_buffer_for_next_flush():
    # asyncio.TimeoutError (query/connection acquisition timeout) is transient
    conn = FakeConn(fail_on={"games"}, fail_exc=asyncio.TimeoutError())
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", GAME)
    await sink.flush()
    assert sink.pending == 1
    conn.fail_on.clear()
    await sink.flush()
    assert sink.pending == 0 and len(conn.calls) == 1


async def test_data_error_skips_only_the_bad_row_siblings_still_written():
    # DataError (e.g. value out of range) skips just that row; siblings land
    conn = FakeConn(data_error_rows={"999"})
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", GAME)
    sink.produce("raw.scoreboard", "999", {**GAME, "game_id": "999"})
    await sink.flush()
    written = [args[0] for _sql, args in conn.single]
    assert written == ["401"]
    assert sink.pending == 0


async def test_start_time_unparseable_string_falls_back_to_now():
    conn = FakeConn()
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", {**GAME, "start_time": "not-a-timestamp"})
    await sink.flush()
    assert conn.calls[0][1][0][8].tzinfo is not None


async def test_close_without_connect_is_a_noop():
    sink = PostgresSink("postgresql://x")
    await sink.close()  # nothing pending, no pool - must not raise


async def test_row_fallback_uses_a_transaction_per_row():
    # the batch attempt and each per-row retry each get their own nested
    # transaction (savepoint) - 1 outer flush tx + 1 failed batch tx + 2 row txs
    conn = FakeConn(fk_rows={"999"})
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", GAME)
    sink.produce("raw.scoreboard", "999", {**GAME, "game_id": "999", "home_team": "ASW"})
    await sink.flush()
    assert conn.tx_entries == 4
    written = [args[0] for _sql, args in conn.single]
    assert written == ["401"]


# --- detach-on-flush, requeue-on-failure,
# a single in-flight flush at a time, the extra transient error classes, the
# catch-all flush_failed/close_unflushed paths, backlog logging, and the
# per-key skip-log dedup. ---------------------------------------------------


@pytest.mark.parametrize(
    "exc",
    [
        asyncpg.AdminShutdownError("shutting down"),
        asyncpg.CannotConnectNowError("starting up"),
        asyncpg.TooManyConnectionsError("too many clients"),
        asyncpg.DeadlockDetectedError("deadlock detected"),
        asyncpg.SerializationError("could not serialize access"),
        asyncpg.QueryCanceledError("canceling statement due to timeout"),
    ],
)
async def test_r2b_additional_transient_classes_keep_buffer_for_next_flush(exc):
    conn = FakeConn(fail_on={"games"}, fail_exc=exc)
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", GAME)
    await sink.flush()
    assert sink.pending == 1
    conn.fail_on.clear()
    await sink.flush()
    assert sink.pending == 0 and len(conn.calls) == 1


async def test_unexpected_exception_requeues_and_reraises_and_logs(monkeypatch):
    spy = _LogSpy()
    monkeypatch.setattr(postgres_module, "logger", spy)

    conn = FakeConn()

    async def boom(sql, rows):
        raise ValueError("boom")

    conn.executemany = boom
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", GAME)
    sink.produce("raw.plays", "401", PLAY)

    with pytest.raises(ValueError, match="boom"):
        await sink.flush()

    assert sink.pending == 2  # requeued - nothing lost even though it wasn't transient
    assert [event for event, _ in spy.errors] == ["sink.flush_failed"]
    _, kw = spy.errors[0]
    assert kw["error"] == "ValueError" and kw["games"] == 1 and kw["plays"] == 1


async def test_close_logs_and_reraises_when_final_flush_fails(monkeypatch):
    spy = _LogSpy()
    monkeypatch.setattr(postgres_module, "logger", spy)

    conn = FakeConn()

    async def boom(sql, rows):
        raise ValueError("boom")

    conn.executemany = boom
    pool = FakePool(conn)
    sink = PostgresSink("postgresql://x", pool=pool)
    sink.produce("raw.plays", "401", PLAY)

    with pytest.raises(ValueError, match="boom"):
        await sink.close()

    assert pool.closed is True  # the pool is still closed even though the flush failed
    assert sink.pending == 1  # requeued by flush(), not lost
    assert "sink.close_unflushed" in [event for event, _ in spy.errors]
    kw = next(kw for event, kw in spy.errors if event == "sink.close_unflushed")
    assert kw["error"] == "ValueError" and kw["games"] == 0 and kw["plays"] == 1


async def test_pending_backlog_logs_once_per_crossing_and_resets_below_threshold(monkeypatch):
    spy = _LogSpy()
    monkeypatch.setattr(postgres_module, "logger", spy)

    sink = PostgresSink("postgresql://x", pool=FakePool(FakeConn()))
    sink._plays = [("seed",)] * PENDING_BACKLOG_THRESHOLD
    sink.produce("raw.plays", "401", PLAY)  # crosses the threshold -> logs once
    sink.produce("raw.plays", "401", PLAY)  # still above -> must not log again

    backlog_events = [event for event, _ in spy.errors if event == "sink.pending_backlog"]
    assert len(backlog_events) == 1
    assert sink.pending == PENDING_BACKLOG_THRESHOLD + 2  # never dropped, still all there

    # Drop back below the threshold: the next produce() should just reset the
    # flag (not log), so a later crossing logs again instead of staying silent.
    sink._plays = sink._plays[:1]
    sink.produce("raw.plays", "401", PLAY)
    assert sink.pending <= PENDING_BACKLOG_THRESHOLD

    sink._plays = [("seed",)] * PENDING_BACKLOG_THRESHOLD
    sink.produce("raw.plays", "401", PLAY)  # crosses again -> logs a second time

    backlog_events = [event for event, _ in spy.errors if event == "sink.pending_backlog"]
    assert len(backlog_events) == 2


async def test_row_skip_logged_once_per_key_but_retried_every_flush(monkeypatch):
    # log once per game_id per process, but keep retrying -
    # the team might get seeded later.
    spy = _LogSpy()
    monkeypatch.setattr(postgres_module, "logger", spy)

    conn = FakeConn(fk_rows={"999"})
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))

    sink.produce("raw.scoreboard", "999", {**GAME, "game_id": "999", "home_team": "ASW"})
    await sink.flush()
    sink.produce("raw.scoreboard", "999", {**GAME, "game_id": "999", "home_team": "ASW"})
    await sink.flush()

    row_skip_events = [event for event, _ in spy.warnings if event == "sink.row_skipped"]
    assert len(row_skip_events) == 1
    assert conn.execute_attempts == 2  # every flush still retried the write


async def test_pool_acquire_timeout_keeps_buffer():
    class TimeoutAcquire:
        def __init__(self, timeout):
            self.timeout = timeout

        async def __aenter__(self):
            assert self.timeout == 5
            raise asyncio.TimeoutError()

        async def __aexit__(self, *exc):
            return False

    class TimeoutPool:
        def acquire(self, timeout=None):
            return TimeoutAcquire(timeout)

    sink = PostgresSink("postgresql://x", pool=TimeoutPool())
    sink.produce("raw.plays", "401", PLAY)
    await sink.flush()
    assert sink.pending == 1


async def test_event_produced_mid_flush_lands_in_a_fresh_buffer_and_survives():
    proceed = asyncio.Event()
    written: list[list[int]] = []

    class SlowConn:
        def transaction(self):
            return _NullTx()

        async def executemany(self, sql, rows):
            await proceed.wait()
            written.append([r[2] for r in rows])

    class SlowPool:
        def acquire(self, timeout=None):
            return _Acquire(SlowConn())

    sink = PostgresSink("postgresql://x", pool=SlowPool())
    sink.produce("raw.plays", "401", PLAY)

    flush_task = asyncio.create_task(sink.flush())
    await asyncio.sleep(0)  # let flush() detach and block inside the write

    assert sink.pending == 0  # detached: the in-flight write owns the old buffer now
    sink.produce("raw.plays", "401", {**PLAY, "sequence_number": 8})
    assert sink.pending == 1  # lands cleanly in the fresh buffer, untouched by flush #1

    proceed.set()
    await flush_task

    # flush #1's success didn't clobber the mid-flush event: it drained it as a
    # second, separate snapshot
    assert written == [[7], [8]]
    assert sink.pending == 0


async def test_overlapping_flush_failure_keeps_its_events_pending():
    # A flush already in flight must not let a second, failing flush's
    # events get lost.
    release = asyncio.Event()
    calls = {"n": 0}

    class RaceConn:
        def __init__(self, n):
            self.n = n

        def transaction(self):
            return _NullTx()

        async def executemany(self, sql, rows):
            if self.n == 1:
                await release.wait()
            else:
                raise OSError("connection reset")  # transient

    class RacePool:
        def acquire(self, timeout=None):
            calls["n"] += 1
            return _Acquire(RaceConn(calls["n"]))

    sink = PostgresSink("postgresql://x", pool=RacePool())
    sink.produce("raw.plays", "A", {**PLAY, "game_id": "A", "sequence_number": 1})

    async def second_flush():
        await asyncio.sleep(0)  # let the first flush take the lock and start writing
        sink.produce("raw.plays", "B", {**PLAY, "game_id": "B", "sequence_number": 7})
        flush2 = asyncio.create_task(sink.flush())
        await asyncio.sleep(0)  # flush2 returned at once: it never races a connection
        assert calls["n"] == 1
        release.set()
        await flush2

    await asyncio.gather(sink.flush(), second_flush())

    assert sink.pending == 1  # B,7 was requeued after its transient failure - never lost


async def test_lock_serializes_flushes_so_game_upserts_commit_in_order():
    # out-of-order game upserts, fixed by the same lock.
    written: list[tuple[int, list[str]]] = []
    first_may_finish = asyncio.Event()

    class OrderedConn:
        def __init__(self, n):
            self.n = n

        def transaction(self):
            return _NullTx()

        async def executemany(self, sql, rows):
            if self.n == 1:
                await first_may_finish.wait()
            written.append((self.n, [r[3] for r in rows]))  # status column

    class OrderedPool:
        def __init__(self):
            self.calls = 0

        def acquire(self, timeout=None):
            self.calls += 1
            return _Acquire(OrderedConn(self.calls))

    sink = PostgresSink("postgresql://x", pool=OrderedPool())
    sink.produce("raw.scoreboard", "401", {**GAME, "status": "live"})

    flush1 = asyncio.create_task(sink.flush())
    await asyncio.sleep(0)  # flush1 holds the lock, blocked mid-write on connection #1

    sink.produce("raw.scoreboard", "401", {**GAME, "status": "final"})
    flush2 = asyncio.create_task(sink.flush())
    await asyncio.sleep(0)  # flush2 returns at once; flush1 drains "final" after "live"

    first_may_finish.set()
    await asyncio.gather(flush1, flush2)

    assert written == [(1, ["live"]), (2, ["final"])]  # commits land in request order


# --- Cancellation is a BaseException, not caught by either except arm: it
# must still requeue instead of losing the snapshot. Also: backlog-log-once,
# error_class on flush_deferred, and ordering/newer-wins under a failed flush.


async def test_flush_deferred_logs_error_class_even_when_str_is_empty(monkeypatch):
    # str(asyncio.TimeoutError()) is "", so the bare error class must
    # still identify what happened.
    spy = _LogSpy()
    monkeypatch.setattr(postgres_module, "logger", spy)

    conn = FakeConn(fail_on={"games"}, fail_exc=asyncio.TimeoutError())
    sink = PostgresSink("postgresql://x", pool=FakePool(conn))
    sink.produce("raw.scoreboard", "401", GAME)
    await sink.flush()

    _, kw = next(item for item in spy.warnings if item[0] == "sink.flush_deferred")
    assert kw["error"] == ""
    assert kw["error_class"] == "TimeoutError"


async def test_transient_failure_requeues_preserving_play_order_and_newer_game_state_wins():
    # a failed flush with plays and a newer game state produced during
    # it must requeue with the old snapshot's plays first (commit order) and
    # the newer, mid-flush game state winning over the stale snapshot.
    proceed = asyncio.Event()

    class Conn:
        def transaction(self):
            return _NullTx()

        async def executemany(self, sql, rows):
            if "plays" in sql:
                await proceed.wait()
                raise OSError("connection reset")  # transient

    class Pool:
        def acquire(self, timeout=None):
            return _Acquire(Conn())

    sink = PostgresSink("postgresql://x", pool=Pool())
    sink.produce("raw.scoreboard", "401", {**GAME, "status": "live"})
    sink.produce("raw.plays", "401", {**PLAY, "sequence_number": 1})

    flush_task = asyncio.create_task(sink.flush())
    await asyncio.sleep(0)  # games write completes; now blocked inside the plays write

    # Produced while the (about-to-fail) flush is still in flight:
    sink.produce("raw.plays", "401", {**PLAY, "sequence_number": 2})
    sink.produce("raw.scoreboard", "401", {**GAME, "status": "final"})

    proceed.set()
    await flush_task

    assert [row[2] for row in sink._plays] == [1, 2]  # snapshot play first, preserving order
    assert sink._games["401"][3] == "final"  # newer game state wins over the stale snapshot
    assert sink.pending == 3  # 1 game + 2 plays - nothing lost


async def test_cancelling_a_flush_requeues_the_snapshot_and_reraises():
    class HangingConn:
        def transaction(self):
            return _NullTx()

        async def executemany(self, sql, rows):
            await asyncio.sleep(10)  # only cancellation ever ends this

    class HangingPool:
        def acquire(self, timeout=None):
            return _Acquire(HangingConn())

    sink = PostgresSink("postgresql://x", pool=HangingPool())
    sink.produce("raw.plays", "401", PLAY)

    task = asyncio.create_task(sink.flush())
    await asyncio.sleep(0)  # let it detach and start (and hang inside) the write
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert sink.pending == 1  # requeued - cancellation did not lose the snapshot


async def test_wait_for_timeout_on_flush_requeues_the_snapshot():
    class HangingConn:
        def transaction(self):
            return _NullTx()

        async def executemany(self, sql, rows):
            await asyncio.sleep(10)

    class HangingPool:
        def acquire(self, timeout=None):
            return _Acquire(HangingConn())

    sink = PostgresSink("postgresql://x", pool=HangingPool())
    sink.produce("raw.plays", "401", PLAY)

    with pytest.raises((asyncio.TimeoutError, TimeoutError)):
        await asyncio.wait_for(sink.flush(), 0.01)

    assert sink.pending == 1  # wait_for's internal cancellation still requeued it


async def test_close_after_a_cancelled_flush_still_writes_the_requeued_events():
    written: list[tuple[str, list]] = []

    class HangThenSucceedConn:
        def __init__(self):
            self.attempts = 0

        def transaction(self):
            return _NullTx()

        async def executemany(self, sql, rows):
            self.attempts += 1
            if self.attempts == 1:
                await asyncio.sleep(10)  # cancelled before this ever returns
            written.append((sql, [r[:2] for r in rows]))

    hang_conn = HangThenSucceedConn()

    class SwitchPool:
        def acquire(self, timeout=None):
            return _Acquire(hang_conn)

        async def close(self):
            pass

    sink = PostgresSink("postgresql://x", pool=SwitchPool())
    sink.produce("raw.plays", "401", PLAY)

    task = asyncio.create_task(sink.flush())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sink.pending == 1

    await sink.close()  # this flush attempt succeeds and writes the requeued play

    assert sink.pending == 0
    assert written == [(UPSERT_PLAY_SQL, [("401", "p1")])]


# --- a flush that finds another in flight returns at once.
# The in-flight flush drains what was produced meanwhile; close() still waits. ---


class _GatedConn:
    """executemany waits on ``gate`` for its first call only; records every write."""

    def __init__(self, gate: asyncio.Event, written: list, on_write=None):
        self.gate = gate
        self.written = written
        self.on_write = on_write
        self.calls = 0

    def transaction(self):
        return _NullTx()

    async def executemany(self, sql, rows):
        self.calls += 1
        if self.calls == 1:
            await self.gate.wait()
        if self.on_write is not None:
            self.on_write()
        self.written.append([r[2] for r in rows])


class _OnePool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self, timeout=None):
        return _Acquire(self.conn)

    async def close(self):
        pass


async def test_flush_while_another_is_in_flight_returns_immediately():
    gate, written = asyncio.Event(), []
    sink = PostgresSink("postgresql://x", pool=_OnePool(_GatedConn(gate, written)))
    sink.produce("raw.plays", "401", {**PLAY, "sequence_number": 1})
    first = asyncio.create_task(sink.flush())
    await asyncio.sleep(0)  # first flush holds the lock, blocked mid-write

    sink.produce("raw.plays", "401", {**PLAY, "sequence_number": 2})
    await asyncio.wait_for(sink.flush(), 0.1)  # does not queue behind the lock
    assert sink.pending == 1  # buffered for the in-flight flush

    gate.set()
    await asyncio.wait_for(first, 1)
    assert written == [[1], [2]]  # the in-flight flush drained seq 2 too
    assert sink.pending == 0


async def test_close_waits_for_an_in_flight_flush_and_writes_everything():
    gate, written = asyncio.Event(), []
    sink = PostgresSink("postgresql://x", pool=_OnePool(_GatedConn(gate, written)))
    sink.produce("raw.plays", "401", {**PLAY, "sequence_number": 1})
    first = asyncio.create_task(sink.flush())
    await asyncio.sleep(0)

    sink.produce("raw.plays", "401", {**PLAY, "sequence_number": 2})
    closing = asyncio.create_task(sink.close())
    await asyncio.sleep(0.01)
    assert not closing.done()  # close()'s final flush waits for the lock

    gate.set()
    await asyncio.wait_for(asyncio.gather(first, closing), 1)
    assert sorted(s for batch in written for s in batch) == [1, 2]
    assert sink.pending == 0


async def test_in_flight_drain_is_bounded_when_producers_never_stop():
    """A producer that adds a play during every write can't pin one flush forever."""
    gate, written = asyncio.Event(), []
    gate.set()
    seq = iter(range(100, 200))
    sink_ref: list[PostgresSink] = []

    def produce_more():
        sink_ref[0].produce("raw.plays", "401", {**PLAY, "sequence_number": next(seq)})

    sink = PostgresSink("postgresql://x", pool=_OnePool(_GatedConn(gate, written, produce_more)))
    sink_ref.append(sink)
    sink.produce("raw.plays", "401", {**PLAY, "sequence_number": 1})
    await asyncio.wait_for(sink.flush(), 1)
    assert len(written) == postgres_module.MAX_DRAIN_ROUNDS
    assert sink.pending == 1  # left for the next flush, not lost


async def test_in_flight_drain_stops_after_a_transient_failure():
    """A deferred (transient) write ends the drain; the events stay buffered."""
    release = asyncio.Event()
    attempts = {"n": 0}

    class Conn:
        def transaction(self):
            return _NullTx()

        async def executemany(self, sql, rows):
            attempts["n"] += 1
            if attempts["n"] == 1:
                await release.wait()
                raise OSError("reset")

    sink = PostgresSink("postgresql://x", pool=_OnePool(Conn()))
    sink.produce("raw.plays", "401", {**PLAY, "sequence_number": 1})
    first = asyncio.create_task(sink.flush())
    await asyncio.sleep(0)
    sink.produce("raw.plays", "401", {**PLAY, "sequence_number": 2})
    await asyncio.wait_for(sink.flush(), 0.1)  # returns at once
    release.set()
    await asyncio.wait_for(first, 1)
    assert attempts["n"] == 1  # no retry storm inside one flush
    assert [r[2] for r in sink._plays] == [1, 2]
