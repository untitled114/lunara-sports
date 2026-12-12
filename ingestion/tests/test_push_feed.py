"""The push feed: what it stores and when it is trusted, on recorded games of tests/fixtures/push.

The poll's plays are ESPN's own summaries of the same games, read by the poll's own parser."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
import structlog

from src.collectors.playbyplay import PlayByPlayCollector
from src.push.document import GameDocument
from src.push.feed import (
    ASK_LIMIT,
    BACK_SECONDS,
    DIFFER_SECONDS,
    FIELDS,
    GONE_SECONDS,
    TAKE_BACK_LIMIT,
    PushFeed,
)
from tests.push_replay import GAME, GAMES, RECORDED, SUMMARIES

pytestmark = pytest.mark.asyncio


class FakeFastcast:
    """A connection the test drives: ``quiet`` is its silence, ``resynced`` the games asked for."""

    def __init__(self) -> None:
        self.quiet = 0.0
        self.connected = True
        self.resynced: list[str] = []
        self.fail = None
        self.closed = False

    def silence(self) -> float:
        return self.quiet

    async def resync(self, game: str) -> None:
        self.resynced.append(game)
        if self.fail:
            raise self.fail

    async def aclose(self) -> None:
        self.closed = True


def poll_plays(game: str, n: int = 0) -> list[dict]:
    """ESPN's summary n of a game as the poll stores it."""
    return PlayByPlayCollector(None, None, game, AsyncMock()).changed_plays(SUMMARIES[game][n])


class Feed:
    def __init__(self, mode: str = "on", game: str = GAME) -> None:
        self.game = game
        self.rec = RECORDED[game]
        self.now = self.rec["messages"][0]["t"]
        self.fastcast = FakeFastcast()
        self.sink = MagicMock()
        self.sink.flush = AsyncMock()
        self.feed = PushFeed(
            self.fastcast,
            self.sink,
            settings=None,
            http=AsyncMock(),
            mode=mode,
            clock=lambda: self.now,
        )
        self.feed.set_live({game})

    @property
    def mid(self) -> int:
        return self.rec["checkpoint"]["mid"]

    def checkpoint(self, mid: int | None = None, data: dict | None = None) -> None:
        data = data or self.rec["checkpoint"]["data"]
        self.feed.on_checkpoint(self.game, mid or self.mid, json.loads(json.dumps(data)))

    def play(self, upto: int | None = None, start: bool = True) -> None:
        """Replay the recording from the checkpoint on, up to the given number of messages."""
        if start:
            self.checkpoint()
        for m in self.rec["messages"][:upto]:
            self.message(m)

    def message(self, m: dict) -> None:
        self.now = max(self.now, m["t"])
        if m["op"] == "I":
            self.feed.on_idle(self.game, m["mid"])
        elif "checkpoint" in m:
            self.feed.on_checkpoint(self.game, m["mid"], json.loads(json.dumps(m["checkpoint"])))
        else:
            self.feed.on_patch(self.game, m["mid"], m["ops"])

    def taken_back(self) -> list[str]:
        return [i for c in self.sink.retract.call_args_list for i in c.args[1]]

    def stored(self) -> list[dict]:
        return [c.kwargs["value"] for c in self.sink.produce.call_args_list]

    def ids(self) -> list[str]:
        return self.feed.document(self.game).play_ids()

    def poll_play(self, n: int = 0, play_id: str | None = None) -> dict:
        plays = poll_plays(self.game, n)
        return next(p for p in plays if play_id is None or p["play_id"] == play_id)


def lacking(f: Feed) -> dict:
    """A play the poll really had (ESPN's next summary) that the copy has not seen."""
    have = set(f.ids())
    return next(p for p in poll_plays(GAME, 1) if p["play_id"] not in have)


def corrected() -> tuple[dict, dict]:
    """Play 480: ESPN's summary first said "personal foul", then "Collin Sexton shooting foul"."""
    return tuple(
        next(p for p in poll_plays(GAME, n) if p["play_id"] == "401910064480") for n in (0, 1)
    )


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


# -- what it stores --------------------------------------------------------------------------


@pytest.mark.parametrize("game", GAMES)
async def test_a_whole_real_game_stores_every_play_and_loses_no_copy(game):
    """Nothing is hidden: three games, one from before tip-off, with every patch kind."""
    f = Feed(game=game)
    f.play()
    await settle()
    assert f.fastcast.resynced == []
    assert f.feed._state(game).lost == 0
    assert {p["play_id"] for p in f.stored()} >= set(f.ids())
    last = {p["play_id"]: p for p in f.stored()}
    for summary in SUMMARIES[game][-1:]:
        assert {p["id"] for p in summary["plays"]} <= set(last)
    assert f.feed.trusted(game)


async def test_each_change_is_stored_once():
    f = Feed()
    f.play()
    states: dict[str, dict] = {}
    for p in f.stored():
        assert states.get(p["play_id"]) != p, "the same play was stored unchanged"
        states[p["play_id"]] = p
    assert f.sink.produce.call_args.kwargs["topic"] == "raw.plays"


async def test_shadow_mode_stores_nothing_but_still_follows_the_game():
    f = Feed("shadow")
    f.play()
    assert f.stored() == []
    assert f.sink.flush.await_count == 0
    assert len(f.ids()) > 300


async def test_a_play_makes_the_feed_flush_the_sink():
    f = Feed()
    task = asyncio.create_task(f.feed.flush_worker())
    f.play(5)
    await settle()
    assert f.sink.flush.await_count >= 1
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_flush_that_fails_is_logged_and_the_next_one_is_still_made():
    f = Feed()
    f.sink.flush = AsyncMock(side_effect=[RuntimeError("no database"), None])
    task = asyncio.create_task(f.feed.flush_worker())
    f.play(1)
    await settle()
    f.feed._dirty.set()
    await settle()
    assert f.sink.flush.await_count == 2
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


# -- the numbering and the copy ----------------------------------------------------------------


async def test_a_number_that_is_skipped_drops_the_copy_and_asks_for_a_new_checkpoint():
    f = Feed()
    f.checkpoint()
    f.feed.on_patch(GAME, f.mid + 3, [])
    await settle()
    assert f.feed.document(GAME) is None and f.fastcast.resynced == [GAME]
    f.checkpoint(f.mid + 3)
    assert f.feed.document(GAME) is not None


async def test_messages_already_in_the_checkpoint_are_ignored():
    f = Feed()
    f.checkpoint(f.mid + 10)
    before = f.ids()
    f.feed.on_patch(GAME, f.mid + 4, [{"op": "remove", "path": "/plays/0"}])
    f.feed.on_idle(GAME, f.mid + 5)
    assert f.ids() == before and f.fastcast.resynced == []


async def test_an_empty_message_counts_in_the_numbering():
    f = Feed()
    f.checkpoint()
    f.feed.on_idle(GAME, f.mid + 1)
    f.feed.on_patch(GAME, f.mid + 2, [])
    await settle()
    assert f.fastcast.resynced == []
    f.feed.on_idle(GAME, f.mid + 9)
    await settle()
    assert f.fastcast.resynced == [GAME]


async def test_a_patch_that_does_not_fit_drops_the_copy():
    f = Feed()
    f.checkpoint()
    f.feed.on_patch(GAME, f.mid + 1, [{"op": "remove", "path": "/plays/999999"}])
    await settle()
    assert f.feed.document(GAME) is None and f.fastcast.resynced == [GAME]


async def test_a_lost_connection_drops_every_copy_and_a_game_that_could_not_be_read_one():
    f = Feed()
    f.checkpoint()
    f.feed.on_game_drop(GAME, "KeyError")
    await settle()
    assert f.feed.document(GAME) is None and f.fastcast.resynced == [GAME]
    f.checkpoint()
    f.feed.on_drop()
    assert f.feed.document(GAME) is None


async def test_a_message_before_any_checkpoint_does_nothing():
    f = Feed()
    f.feed.on_patch(GAME, 5, [])
    f.feed.on_idle(GAME, 6)
    await settle()
    assert f.feed.document(GAME) is None and f.fastcast.resynced == []


# -- asking for a copy again: limited -----------------------------------------------------------


async def test_a_copy_that_never_comes_is_asked_for_less_and_less_and_then_not_at_all():
    """Real: ESPN renews a checkpoint every few seconds; one that fails must not be asked for in a
    loop (30 fetches in 5 seconds in a review's replay)."""
    f = Feed()
    f.checkpoint()
    times = []
    for _ in range(40):
        f.feed.on_game_drop(GAME, "KeyError")  # each one fails at once, as a bad checkpoint does
        f.feed.tick()
        await settle()
        times.append(len(f.fastcast.resynced))
        f.now += 30
    assert len(f.fastcast.resynced) == ASK_LIMIT
    asked = len(f.fastcast.resynced)
    f.now += 3600
    f.feed.tick()
    f.feed.on_game_drop(GAME, "KeyError")
    await settle()
    assert len(f.fastcast.resynced) == asked


async def test_asking_waits_fifteen_seconds_then_longer():
    f = Feed()
    f.feed.on_drop()
    f.now += 15
    f.feed.tick()
    await settle()
    assert f.fastcast.resynced == [GAME]
    f.now += 14
    f.feed.tick()
    await settle()
    assert f.fastcast.resynced == [GAME]
    f.now += 1
    f.feed.tick()
    await settle()
    assert f.fastcast.resynced == [GAME, GAME]
    f.now += 20
    f.feed.tick()
    await settle()
    assert len(f.fastcast.resynced) == 2  # the next wait is 30 s
    f.now += 10
    f.feed.tick()
    await settle()
    assert len(f.fastcast.resynced) == 3


async def test_a_copy_that_lasted_a_minute_gives_the_asks_back():
    f = Feed()
    for _ in range(4):
        f.feed.on_game_drop(GAME, "KeyError")
        f.now += 200
        f.feed.tick()
        await settle()
        f.checkpoint()
        f.now += 61
        f.feed.tick()
    assert f.feed._state(GAME).asks == 0


async def test_a_failing_resync_is_logged_not_raised():
    f = Feed()
    f.fastcast.fail = RuntimeError("closed")
    f.feed.on_game_drop(GAME, "x")
    with structlog.testing.capture_logs() as logs:
        await settle()
    assert any(x["event"] == "push.resync_failed" for x in logs)


# -- trust -------------------------------------------------------------------------------------


async def test_trusted_with_a_copy_that_is_fresh():
    f = Feed()
    assert not f.feed.trusted(GAME)  # nothing yet
    f.checkpoint()
    assert f.feed.trusted(GAME)
    f.fastcast.quiet = 121
    assert not f.feed.trusted(GAME)
    f.fastcast.quiet = 119
    assert f.feed.trusted(GAME)
    assert not f.feed.trusted("another game")


async def test_the_poll_leaves_a_play_the_push_has_and_stores_one_it_lacks_after_20_seconds():
    f = Feed()
    f.checkpoint()
    assert f.feed.accepts(GAME, f.poll_play(0)) is False
    play = lacking(f)
    assert f.feed.accepts(GAME, play) is False
    f.now += 19
    assert f.feed.accepts(GAME, play) is False
    f.now += 1
    assert f.feed.accepts(GAME, play) is True


async def test_without_a_trusted_push_the_poll_stores_everything():
    f = Feed()
    play = f.poll_play(0)
    assert f.feed.accepts(GAME, play) is True
    f.checkpoint()
    assert f.feed.accepts(GAME, play) is False
    f.feed.on_drop()
    assert f.feed.accepts(GAME, play) is True
    assert f.feed.accepts("a game that is not live", play) is True


async def test_a_play_the_push_could_not_parse_is_left_to_the_poll():
    """A first version that does not parse is not "the push has it": the poll stores it after 20 s,
    and it is read when it parses."""
    f = Feed()
    f.checkpoint()
    key = f.ids()[-1]
    play = next(p for p in poll_plays(GAME, 1) if p["play_id"] == key)
    op = {"op": "replace", "path": f"/entities/plays/{key}/sequenceNumber", "value": None}
    # take the play away and give it back unreadable
    f.feed.on_patch(GAME, f.mid + 1, [{"op": "remove", "path": f"/entities/plays/{key}"}])
    f.feed._state(GAME).plays.forget()
    f.feed._state(GAME).push_seen.clear()
    f.feed.document(GAME)._doc["entities"]["plays"][key] = json.loads(
        json.dumps(RECORDED[GAME]["checkpoint"]["data"]["entities"]["plays"][key])
    )
    f.feed.on_patch(GAME, f.mid + 2, [op])
    assert f.feed.accepts(GAME, play) is False
    f.now += 20
    assert f.feed.accepts(GAME, play) is True


async def test_shadow_measures_what_it_would_have_done_and_never_holds_the_poll_back():
    f = Feed("shadow")
    f.checkpoint()
    assert f.feed.accepts(GAME, f.poll_play(0)) is True
    play = lacking(f)
    f.feed.accepts(GAME, play)
    f.now += 31
    assert f.feed.accepts(GAME, play) is True
    assert not f.feed.trusted(GAME)  # it was measured


async def test_a_play_the_push_lacks_for_30_seconds_drops_the_copy_and_asks_once():
    f = Feed()
    f.checkpoint()
    play = lacking(f)
    f.feed.accepts(GAME, play)
    f.now += 20
    assert f.feed.accepts(GAME, play) is True  # stored at 20 s, then never offered again
    f.now += 11
    assert not f.feed.trusted(GAME)
    f.feed.tick()
    await settle()
    assert f.feed.document(GAME) is None and f.fastcast.resynced == [GAME]


async def test_after_a_new_checkpoint_a_missing_play_is_left_to_the_poll_and_the_copy_trusted_again():
    f = Feed()
    f.checkpoint()
    play = lacking(f)
    f.feed.accepts(GAME, play)
    f.now += 31
    f.feed.tick()
    await settle()
    f.checkpoint()
    assert f.feed.trusted(GAME)  # the new checkpoint lacks it too: it is the poll's to store
    assert f.feed.accepts(GAME, play) is True
    f.now += 300
    f.feed.tick()
    await settle()
    assert f.feed.trusted(GAME) and f.fastcast.resynced == [GAME]


async def test_a_missing_play_the_next_checkpoint_brings_is_not_missing_any_more():
    f = Feed()
    f.checkpoint()
    play = lacking(f)
    f.feed.accepts(GAME, play)
    f.now += 31
    f.feed.tick()
    await settle()
    newer = GameDocument(json.loads(json.dumps(RECORDED[GAME]["checkpoint"]["data"])))
    for m in RECORDED[GAME]["messages"][:200]:
        if m["op"] != "I":
            newer.apply(m["ops"])
    assert play["play_id"] in newer.play_ids()
    f.checkpoint(data=newer._doc)
    assert f.feed.accepts(GAME, play) is False  # the push has it
    assert play["play_id"] not in f.feed._state(GAME).poll_only


async def test_while_the_copy_is_not_trusted_the_push_stores_nothing_then_everything():
    f = Feed()
    f.play(40)
    stored = len(f.stored())
    f.fastcast.quiet = 500
    f.play(120, start=False)
    assert len(f.stored()) == stored  # nothing while it is not trusted
    f.fastcast.quiet = 0
    f.feed.tick()
    reported = {p["play_id"] for p in f.stored()}
    assert reported >= set(f.ids())  # and everything it has, once it is


async def test_a_short_loss_leaves_nothing_older_behind():
    """After a loss the next copy is stored whole, so an older poll version does not stay."""
    f = Feed()
    f.play(200)
    f.feed.on_drop()
    f.sink.produce.reset_mock()
    f.play(200)  # the same checkpoint and messages, as a reconnect brings
    again = {p["play_id"]: p for p in f.stored()}
    assert set(again) >= set(f.ids())


async def test_two_sources_that_differ_for_four_minutes_leave_the_game_to_the_poll():
    f = Feed()
    f.play()  # the push has the newest text of every play
    old, new = corrected()
    assert f.feed.accepts(GAME, old) is False  # the push has it: refused, and compared
    for _ in range(239):
        f.now += 1
        f.feed.accepts(GAME, old)  # the poll asks about a waiting play every second
    f.feed.tick()
    assert f.feed.trusted(GAME)
    f.now += 1
    f.feed.accepts(GAME, old)
    with structlog.testing.capture_logs() as logs:
        f.feed.tick()
    said = [x for x in logs if x["event"] == "push.fields_differ"]
    assert said and said[0]["play_id"] == old["play_id"]
    assert not f.feed.trusted(GAME)
    f.now += 1000
    f.feed.tick()
    f.checkpoint()
    f.feed.on_patch(GAME, f.mid + 1, [])
    assert not f.feed.trusted(GAME) and f.feed.document(GAME) is None  # for the rest of the game
    assert f.feed.accepts(GAME, new) is True
    await settle()


async def test_the_polls_own_silence_is_not_a_difference():
    """A poll that stopped (blocked, or its circuit open) leaves no difference to judge by."""
    f = Feed()
    f.play()
    old, _ = corrected()
    f.feed.accepts(GAME, old)
    f.now += 400  # the poll is away: nothing is asked
    f.feed.tick()
    assert f.feed.trusted(GAME)
    f.feed.accepts(GAME, old)  # it is back, 400 s later, still with the older text
    f.now += 100
    f.feed.accepts(GAME, old)
    f.feed.tick()
    assert f.feed.trusted(GAME)  # 100 s of the poll's time, not 500


async def test_in_shadow_a_difference_is_only_logged_and_the_measuring_goes_on():
    f = Feed("shadow")
    f.play()
    old, _ = corrected()
    for _ in range(245):
        f.feed.accepts(GAME, old)
        f.now += 1
    with structlog.testing.capture_logs() as logs:
        f.feed.tick()
    assert any(x["event"] == "push.fields_differ" for x in logs)
    assert f.feed.document(GAME) is not None
    report = f.feed.finish(GAME, {})
    assert report["field_mismatches"] == 0 and report["push_only"] > 0


async def test_every_new_checkpoint_stores_the_whole_game_again():
    """A copy that replaces another (a pointer, a resync) must not leave older rows behind."""
    f = Feed()
    f.play(50)
    f.sink.produce.reset_mock()
    f.checkpoint(data=f.feed.document(GAME)._doc, mid=f.feed._state(GAME).mid)
    assert {p["play_id"] for p in f.stored()} == set(f.ids())


async def test_every_game_loses_its_copy_when_the_connection_goes():
    second = "401910065"
    f = Feed()
    f.feed.set_live({GAME, second})
    f.checkpoint()
    f.feed.on_checkpoint(second, 1, json.loads(json.dumps(RECORDED[second]["checkpoint"]["data"])))
    f.feed.on_drop()
    assert f.feed.document(GAME) is None and f.feed.document(second) is None


async def test_a_game_stays_until_it_is_finished():
    """The final poll still asks about it after the scoreboard dropped it from the live games."""
    f = Feed()
    f.checkpoint()
    f.feed.set_live(set())
    assert f.feed.accepts(GAME, f.poll_play(0)) is False  # still the push's
    f.feed.finish(GAME, {})
    assert GAME not in f.feed._live
    assert f.feed.accepts(GAME, f.poll_play(0)) is True


async def test_an_ask_that_cannot_be_sent_is_not_counted():
    f = Feed()
    f.fastcast.connected = False
    f.feed.on_drop()
    for _ in range(40):
        f.now += 30
        f.feed.tick()
        f.feed.on_game_drop(GAME, "x")
    await settle()
    assert f.fastcast.resynced == [] and f.feed._state(GAME).asks == 0
    f.fastcast.connected = True
    f.feed.tick()
    await settle()
    assert f.fastcast.resynced == [GAME]


async def test_a_play_the_push_brings_later_is_not_the_polls_any_more():
    f = Feed()
    f.checkpoint()
    play = lacking(f)
    f.feed.accepts(GAME, play)
    f.now += 31
    f.feed.tick()
    await settle()
    f.checkpoint()
    assert play["play_id"] in f.feed._state(GAME).poll_only
    f.play(250, start=False)  # the recording's messages bring it
    assert play["play_id"] in f.feed._state(GAME).push_seen
    assert play["play_id"] not in f.feed._state(GAME).poll_only
    assert f.feed.accepts(GAME, play) is False


async def test_the_compared_fields_are_the_collectors_own():
    """The order of FIELDS is the order of the collector's fingerprint."""
    from src.collectors.playbyplay import _fingerprint
    from src.push.feed import FIELDS as FEED_FIELDS

    play = PlayByPlayCollector(None, None, GAME, AsyncMock())
    real = play.changed_plays(SUMMARIES[GAME][0])[0]
    from src.schemas.events import PlayEvent

    event = PlayEvent(**real)
    assert _fingerprint(event) == tuple(real[k] for k in FEED_FIELDS)


async def test_a_difference_that_goes_away_is_forgotten():
    f = Feed()
    f.play()
    old, new = corrected()
    f.feed.accepts(GAME, old)
    assert f.feed._state(GAME).differs
    f.feed.accepts(GAME, new)
    assert not f.feed._state(GAME).differs
    f.now += 200
    f.feed.tick()
    assert f.feed.trusted(GAME)


async def test_the_order_espn_lists_plays_in_is_not_a_difference():
    """BOS @ DAL: ESPN's push lists a block and its rebound the other way than its summary."""
    second = "401910065"
    f = Feed(game=second)
    f.play()
    for play_id in ("4019100659", "40191006510"):
        poll = next(p for p in poll_plays(second, 3) if p["play_id"] == play_id)
        f.feed.accepts(second, poll)
    assert f.feed._state(second).push_seen.keys() >= {"4019100659", "40191006510"}
    assert not f.feed._state(second).differs


async def test_messages_of_a_game_that_is_over_do_nothing():
    f = Feed()
    f.play(80)
    f.feed.finish(GAME, {})
    f.sink.produce.reset_mock()
    f.play(90)
    f.feed.on_game_drop(GAME, "x")
    f.feed.on_idle(GAME, 10**9)
    await settle()
    assert f.stored() == [] and f.fastcast.resynced == []
    assert f.feed.document(GAME) is None and GAME not in f.feed._games


async def test_finishing_a_game_that_was_never_followed_reports_nothing():
    f = Feed()
    assert f.feed.finish("another game", {}) is None


# -- the report ------------------------------------------------------------------------------------


async def test_the_report_says_how_far_ahead_the_push_was():
    f = Feed("shadow")
    f.play(80)
    ids, before = set(f.ids()), {k["$key"] for k in f.rec["checkpoint"]["data"]["plays"]}
    seen_by_poll = [p for p in poll_plays(GAME, 1) if p["play_id"] in ids]
    f.now += 100
    for play in seen_by_poll:
        f.feed.accepts(GAME, play)
    report = f.feed.finish(GAME, {})
    # a play that was there before the push began is not measured
    assert report["both"] == len({p["play_id"] for p in seen_by_poll} - before) > 0
    assert report["poll_only"] == 0
    assert report["push_only"] == len(ids - before) - report["both"]
    assert report["median_lead_s"] > 0
    assert report["worst_lead_s"] <= report["median_lead_s"] <= report["best_lead_s"]


async def test_the_report_counts_what_each_side_lacked_and_where_they_differ():
    f = Feed("shadow")
    f.play()
    ids, before = set(f.ids()), {k["$key"] for k in f.rec["checkpoint"]["data"]["plays"]}
    new = sorted(ids - before)
    polled = [p for p in poll_plays(GAME, 3) if p["play_id"] in ids]  # ESPN's final summary
    unseen = new[0]  # a play the push stored and the poll never saw
    for play in polled:
        if play["play_id"] != unseen:
            f.feed.accepts(GAME, play)
    mine = f.feed._state(GAME).plays.fingerprints
    # ESPN's first summary of the game differs from the final fields on plays it corrected later.
    old = {p["play_id"]: p for p in poll_plays(GAME, 0)}
    wrong = {
        k: tuple(p[c] for c in FIELDS)
        for k, p in old.items()
        if k in mine and any(p[c] != mine[k][n] for n, c in enumerate(FIELDS) if c != "espn_order")
    }
    assert wrong
    k = next(iter(mine.keys() - wrong.keys()))
    reordered = {k: tuple(999 if c == "espn_order" else mine[k][n] for n, c in enumerate(FIELDS))}
    report = f.feed.finish(GAME, {**wrong, **reordered})
    taken_back = {
        o["path"].split("/")[-1]
        for m in f.rec["messages"]
        for o in m.get("ops", [])
        if o["op"] == "remove"
        and o["path"].startswith("/entities/plays/")
        and o["path"].count("/") == 3
    }
    assert report["push_only"] == 1  # the play above
    assert report["taken_back"] == len(taken_back - ids) == 3
    assert report["poll_only"] == 0
    assert report["field_mismatches"] == len(wrong)  # order alone is not a difference


async def test_the_report_counts_lost_copies_and_untrusted_time():
    f = Feed("shadow")
    f.checkpoint()
    f.feed.on_patch(GAME, f.mid + 5, [])
    f.feed.tick()
    f.feed.tick()
    report = f.feed.finish(GAME, {})
    assert report["copies_lost"] == 1 and report["untrusted_s"] == 10


async def test_the_report_is_logged_once_when_a_game_finishes():
    f = Feed("shadow")
    f.play(80)
    with structlog.testing.capture_logs() as logs:
        f.feed.finish(GAME, {})
        f.feed.finish(GAME, {})
    said = [x for x in logs if x["event"] == "push.shadow_game"]
    assert len(said) == 1 and said[0]["game_id"] == GAME


# -- running ---------------------------------------------------------------------------------------


async def test_run_starts_the_writer_and_the_ticker_and_closes_its_client():
    f = Feed()
    seen = {"tick": 0}
    f.feed.tick = lambda: seen.__setitem__("tick", seen["tick"] + 1)
    gate = asyncio.Event()

    async def follow(*_):
        await gate.wait()

    f.fastcast.run = follow
    import src.push.feed as module

    old, module.TICK_SECONDS = module.TICK_SECONDS, 0.01
    task = asyncio.create_task(f.feed.run())
    try:
        f.checkpoint()
        await asyncio.sleep(0.1)
        assert seen["tick"] >= 1  # the ticker runs
        assert f.sink.flush.await_count >= 1  # and the writer
    finally:
        module.TICK_SECONDS = old
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert f.fastcast.closed
    assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]


async def test_a_tick_that_fails_is_logged_and_the_ticker_goes_on():
    f = Feed()
    calls = []

    def tick():
        calls.append(1)
        raise RuntimeError("boom")

    f.feed.tick = tick
    import src.push.feed as module

    old, module.TICK_SECONDS = module.TICK_SECONDS, 0.01
    with structlog.testing.capture_logs() as logs:
        task = asyncio.create_task(f.feed._ticker())
        await asyncio.sleep(0.06)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    module.TICK_SECONDS = old
    assert len(calls) > 1 and any(x["event"] == "push.tick_failed" for x in logs)


# -- plays ESPN takes back ------------------------------------------------------------------------


def copies(game: str):
    """The recorded game after each of its messages, followed without the feed."""
    rec = RECORDED[game]
    document = GameDocument(json.loads(json.dumps(rec["checkpoint"]["data"])))
    for n, m in enumerate(rec["messages"]):
        if "checkpoint" in m:
            document = GameDocument(json.loads(json.dumps(m["checkpoint"])))
        elif m["op"] != "I":
            document.apply(m["ops"])
        yield n, document


def gone(game: str) -> dict[str, int]:
    """ESPN's take-backs in a recording: the play and the message that removed it."""
    out, have = {}, set()
    for n, document in copies(game):
        ids = set(document.play_ids())
        out |= {play: n for play in have - ids}
        have = ids
    return out


def copy_at(game: str, n: int) -> dict:
    return next(json.loads(json.dumps(d._doc)) for i, d in copies(game) if i == n)


@pytest.mark.parametrize(("game", "count"), list(zip(GAMES, (3, 4, 3), strict=True)))
async def test_every_play_espn_takes_back_is_taken_back_at_once_and_once(game, count):
    expected = gone(game)
    assert len(expected) == count
    f, seen = Feed(game=game), {}
    f.checkpoint()
    for n, m in enumerate(f.rec["messages"]):
        before = len(f.taken_back())
        f.message(m)
        for play_id in f.taken_back()[before:]:
            assert play_id not in seen
            seen[play_id] = n
    assert seen == expected
    assert {c.args[0] for c in f.sink.retract.call_args_list} == {game}


def polled(f: Feed, n: int) -> set[str]:
    """ESPN's poll answers with summary n of the game: what it lists, and what it offers again."""
    return f.feed.listed(f.game, {str(p["id"]) for p in SUMMARIES[f.game][n]["plays"]})


async def test_a_play_taken_back_is_written_soon():
    f = Feed()
    f.play(425)
    f.feed.on_drop()
    f.checkpoint(f.rec["messages"][440]["mid"], copy_at(GAME, 440))
    worker = asyncio.create_task(f.feed.flush_worker())
    for _ in range(5):
        await asyncio.sleep(0)
    f.sink.flush.reset_mock()  # what the checkpoint brought is written
    f.now += GONE_SECONDS
    polled(f, 3)
    f.feed.tick()
    for _ in range(5):
        await asyncio.sleep(0)
    worker.cancel()
    assert f.taken_back() == ["401910064621"]
    f.sink.flush.assert_awaited_once()


async def test_in_shadow_take_backs_are_only_counted():
    f = Feed("shadow")
    f.play()
    f.sink.retract.assert_not_called()
    assert f.feed.finish(GAME, {})["taken_back"] == 3


async def test_a_copy_that_is_not_trusted_takes_nothing_back_until_it_is():
    f = Feed()
    f.play(429)
    f.fastcast.quiet = 200.0
    f.message(f.rec["messages"][429])
    assert f.taken_back() == []
    f.fastcast.quiet = 0.0
    f.feed.tick()
    assert f.taken_back() == ["401910064621"]


async def test_after_a_lost_copy_a_play_must_be_gone_for_a_while():
    f = Feed()
    f.play(425)
    f.feed.on_drop()
    f.checkpoint(f.rec["messages"][440]["mid"], copy_at(GAME, 440))
    f.feed.tick()
    f.now += GONE_SECONDS - 1
    polled(f, 3)  # ESPN's poll does not list it
    f.feed.tick()
    assert f.taken_back() == []
    f.now += 1
    polled(f, 3)
    f.feed.tick()
    assert f.taken_back() == ["401910064621"]  # (625 came and went while there was no copy)


async def test_a_checkpoint_older_than_what_was_seen_takes_nothing_back():
    """The connection comes back with an older checkpoint: its messages bring the plays again."""
    f = Feed()
    f.play(300)
    f.feed.on_drop()
    f.checkpoint()
    f.feed.tick()
    f.play(300, start=False)
    f.now += GONE_SECONDS + 1
    polled(f, 3)
    f.feed.tick()
    assert f.taken_back() == []


async def test_a_play_gone_from_one_checkpoint_after_another_is_not_gone_since_the_first():
    f = Feed()
    f.play(425)
    f.feed.on_drop()
    f.checkpoint(f.rec["messages"][440]["mid"], copy_at(GAME, 440))
    f.now += GONE_SECONDS - 1
    f.feed.on_drop()
    f.checkpoint(f.rec["messages"][440]["mid"], copy_at(GAME, 440))
    f.now += 2
    polled(f, 3)
    f.feed.tick()
    assert f.taken_back() == []


async def test_a_play_taken_back_and_sent_again_is_stored_again():
    """Unchanged and where it was: with the operations that first brought it, at its last place."""
    f, play_id = Feed(), "401910064621"
    f.play(429)
    place = f.ids().index(play_id)
    was = f.feed._state(GAME).plays.fingerprints[play_id]
    f.message(f.rec["messages"][429])
    assert f.taken_back() == [play_id]
    brought = next(
        m for m in f.rec["messages"] if any(play_id in o["path"] for o in m.get("ops", []))
    )
    entity, listed = (o for o in brought["ops"] if o["op"] == "add" and play_id in json.dumps(o))
    entity = {**entity, "value": copy_at(GAME, 428)["entities"]["plays"][play_id]}
    f.sink.produce.reset_mock()
    mid = f.rec["messages"][429]["mid"]
    f.feed.on_patch(GAME, mid + 1, [entity, {**listed, "path": f"/plays/{place}"}])
    assert f.feed._state(GAME).plays.fingerprints[play_id] == was
    assert [p["play_id"] for p in f.stored()].count(play_id) == 1
    f.message({**f.rec["messages"][429], "mid": mid + 2})
    assert f.taken_back() == [play_id] * 2


def both_listed() -> tuple[Feed, dict]:
    """BOS @ DAL after ESPN took play 456 back, and the play as ESPN's poll still lists it."""
    f = Feed(game="401910065")
    f.play(369)
    assert f.taken_back() == ["401910065492", "401910065456"]
    return f, next(p for p in poll_plays("401910065", 1) if p["play_id"] == "401910065456")


async def test_the_poll_does_not_put_a_play_back_that_was_just_taken_back():
    f, play = both_listed()
    for _ in range(BACK_SECONDS - 1):
        assert play["play_id"] in polled(f, 1)  # the poll is to offer it again...
        assert not f.feed.accepts(f.game, play)  # ... and is told no
        f.now += 1
        f.feed.tick()
    assert f.feed.trusted(f.game)  # and it does not make the copy suspect
    f.feed.on_drop()
    assert not f.feed.accepts(f.game, play)  # nor does a lost connection bring it back


async def test_a_play_the_poll_lists_two_minutes_later_is_the_polls_and_the_copy_is_wrong():
    f, play = both_listed()
    f.now += BACK_SECONDS
    with structlog.testing.capture_logs() as logs:
        assert f.feed.accepts(f.game, play)
        assert f.feed.accepts(f.game, play)
    assert [(e["event"], e.get("play_id")) for e in logs] == [
        ("push.take_back_wrong", "401910065456"),
        ("push.copy_lost", None),
    ]
    assert f.feed.document(f.game) is None and not f.feed.trusted(f.game)
    await asyncio.sleep(0)
    assert f.fastcast.resynced == [f.game]
    assert "401910065456" not in polled(f, 1)
    f.checkpoint(f.rec["messages"][369]["mid"], copy_at(f.game, 369))
    f.play(400, start=False)
    assert f.taken_back().count("401910065456") == 1


async def test_a_play_the_poll_stored_itself_comes_back_too():
    """Through the poll's own collector: it stored the play (there was no copy yet), ESPN's push took
    it back, and the poll still lists it."""
    f = Feed(game="401910065")
    produced: list[str] = []
    sink = MagicMock()
    sink.flush = AsyncMock()
    sink.produce.side_effect = lambda topic, key, value: produced.append(value["play_id"])
    poll = PlayByPlayCollector(
        None,
        sink,
        f.game,
        AsyncMock(),
        gate=lambda play: f.feed.accepts(f.game, play),
        listed=lambda ids: f.feed.listed(f.game, ids),
    )
    poll.collect = AsyncMock(side_effect=lambda: poll.changed_plays(SUMMARIES[f.game][1]))
    await poll.poll()
    assert "401910065456" in produced  # no copy: the poll stored everything
    f.play(369)
    assert "401910065456" in f.taken_back()
    produced.clear()
    for _ in range(BACK_SECONDS):
        await poll.poll()
        assert "401910065456" not in produced
        f.now += 1
    await poll.poll()
    assert "401910065456" in produced
    produced.clear()
    await poll.poll()
    assert "401910065456" not in produced


@pytest.mark.parametrize("game", ["401910067", "401910065"])
async def test_a_copy_that_suddenly_lacks_many_plays_is_wrong_and_takes_nothing_back(game):
    """The game's own first checkpoint comes again as if it were the newest (NO @ SAC: from before
    tip-off; BOS @ DAL: 269 plays, with their older fields)."""
    f = Feed(game=game)
    f.play(500)
    before, n = f.taken_back(), len(f.ids())
    f.sink.produce.reset_mock()
    f.checkpoint(f.rec["messages"][499]["mid"] + 1)
    assert n - len(f.rec["checkpoint"]["data"].get("plays") or []) > TAKE_BACK_LIMIT
    assert f.taken_back() == before and f.stored() == []
    assert not f.feed.trusted(game)
    await asyncio.sleep(0)
    assert f.fastcast.resynced == [game]


async def test_the_most_that_ever_left_at_once_is_one():
    for game in GAMES:
        at = list(gone(game).values())
        assert max(at.count(n) for n in at) == 1 < TAKE_BACK_LIMIT


@pytest.mark.parametrize("game", ["401910067", "401910065"])
async def test_a_new_checkpoint_that_lacks_what_the_poll_lists_takes_nothing_back(game):
    f = Feed(game=game)
    f.play()
    before = f.taken_back()
    f.feed.on_drop()
    f.checkpoint(f.rec["messages"][-1]["mid"])  # the old one again
    for _ in range(BACK_SECONDS - 1):
        polled(f, 3)
        f.feed.tick()
        f.now += 1
    assert f.taken_back() == before and f.feed.document(game) is not None
    f.now += 2
    polled(f, 3)
    assert f.feed.document(game) is None  # the copy is wrong: another is asked for
    f.feed.tick()
    assert f.taken_back() == before


async def test_without_the_poll_a_new_checkpoint_takes_nothing_back():
    f = Feed()
    f.play(425)
    polled(f, 3)
    f.feed.on_drop()
    f.checkpoint(f.rec["messages"][440]["mid"], copy_at(GAME, 440))
    f.now += GONE_SECONDS + 60  # the poll has not answered since
    f.feed.tick()
    assert f.taken_back() == []


async def test_a_difference_in_a_play_that_was_taken_back_is_no_difference():
    """LAL @ HOU play 624 was corrected before ESPN took it back; the poll still has it as it was."""
    f, play_id = Feed(), "401910064624"
    f.play(457)
    place = next(n for n, d in copies(GAME) if play_id in d.play_ids())
    early = PlayByPlayCollector(None, None, GAME, AsyncMock())
    old = {
        p["play_id"]: p
        for n, d in copies(GAME)
        if n == place
        for p in early.changed_plays(d.summary())
    }[play_id]
    f.feed.accepts(GAME, old)
    assert play_id in f.feed._state(GAME).differs
    f.message(f.rec["messages"][458 - 1])
    f.message(f.rec["messages"][458])
    assert play_id in f.taken_back()
    for _ in range(DIFFER_SECONDS // 5 + 1):  # the poll is there all the time
        f.now += 5
        polled(f, 3)
        f.feed.tick()
    assert f.feed.document(GAME) is not None and not f.feed._state(GAME).differs_for_good


async def test_shadow_shows_a_take_back_that_was_wrong():
    """With the poll's own collector, which stores everything in shadow."""
    f = Feed("shadow", game="401910065")
    poll = PlayByPlayCollector(
        None,
        MagicMock(flush=AsyncMock()),
        f.game,
        AsyncMock(),
        gate=lambda play: f.feed.accepts(f.game, play),
        listed=lambda ids: f.feed.listed(f.game, ids),
    )
    poll.collect = AsyncMock(side_effect=lambda: poll.changed_plays(SUMMARIES[f.game][1]))
    with structlog.testing.capture_logs() as logs:
        f.play(369)
        for _ in range(BACK_SECONDS + 1):
            await poll.poll()
            f.now += 1
    events = [e["event"] for e in logs]
    assert "push.would_take_back" in events and "push.taken_back" not in events
    assert events.count("push.take_back_wrong") == 1
    f.sink.retract.assert_not_called()
    report = f.feed.finish(f.game, {})
    assert report["taken_back"] == 2 and report["taken_back_wrong"] == 1


async def test_the_report_counts_a_taken_back_play_the_poll_still_lists_at_the_end():
    f, _ = both_listed()
    polled(f, 1)
    assert f.feed.finish(f.game, {})["taken_back_wrong"] == 1


async def test_a_play_the_poll_no_longer_lists_is_not_missing():
    """The connection comes up after ESPN took a play back, while the poll still listed it."""
    f = Feed(game="401910065")
    play = next(p for p in poll_plays(f.game, 1) if p["play_id"] == "401910065456")
    f.checkpoint(f.rec["messages"][380]["mid"], copy_at(f.game, 380))
    assert not f.feed.accepts(f.game, play)
    assert "401910065456" in f.feed._state(f.game).missing
    f.now += 15
    polled(f, 2)  # the poll has dropped it
    f.now += 60
    f.feed.tick()
    assert f.feed.document(f.game) is not None
    await asyncio.sleep(0)
    assert f.fastcast.resynced == []


async def test_what_the_poll_lists_of_a_game_that_is_not_live_says_nothing():
    f = Feed()
    assert f.feed.listed("another game", {"1"}) == set()


async def test_a_game_left_to_the_poll_is_the_polls_with_its_taken_back_plays():
    f, play = both_listed()
    f.feed._state(f.game).differs_for_good = True
    assert f.feed.accepts(f.game, play)


async def test_a_taken_back_play_the_poll_saw_is_not_one_the_push_lacked():
    f, play = both_listed()
    f.feed.accepts(f.game, play)
    report = f.feed.finish(f.game, {})
    assert report["poll_only"] == 0 and report["taken_back"] == 2
