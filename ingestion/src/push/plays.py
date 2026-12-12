"""Plays from a game's pushed copy, read by the same collector as ESPN's summary."""

from __future__ import annotations

from src.collectors.playbyplay import PlayByPlayCollector
from src.config import Settings
from src.http.espn import EspnHttp
from src.push.document import GameDocument
from src.sinks.base import EventSink


class PushPlays:
    """The plays of one game that are new or changed in its copy since the last look."""

    def __init__(self, game_id: str, settings: Settings, sink: EventSink, http: EspnHttp) -> None:
        self._args = (settings, sink, game_id, http)
        self._collector = self._new()

    def _new(self) -> PlayByPlayCollector:
        # Its own collector: the memory of what was reported is this source's, not the poll's.
        # A play that does not parse is tried again: ESPN often completes it in a moment.
        return PlayByPlayCollector(*self._args, skip_forever=False)

    def forget(self) -> None:
        """Forget what was reported: everything in the copy is new again."""
        self._collector = self._new()

    def drop(self, play_id: str) -> None:
        """Forget one play: if it comes again it is new."""
        self._collector.drop(play_id)

    @property
    def fingerprints(self) -> dict[str, tuple]:
        """The last fields reported of each play, as the poll's collector keeps them."""
        return self._collector.fingerprints

    def changed(self, document: GameDocument) -> list[dict]:
        return self._collector.changed_plays(document.summary())
