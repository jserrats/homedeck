"""Drive the deck's display from an occupancy/presence sensor.

The display turns on as soon as the sensor reports ``on``, but only turns off
once the sensor has reported ``off`` continuously for ``off_delay`` seconds, so
a sensor that briefly drops out (someone sitting still) doesn't blank the deck.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable

logger = logging.getLogger(__name__)

DEFAULT_OFF_DELAY = 30.0


class OccupancyFollower:
    def __init__(
        self,
        set_display_on: Callable[[bool], None],
        off_delay: float = DEFAULT_OFF_DELAY,
        timer_factory: Callable[[float, Callable[[], None]], threading.Timer] = threading.Timer,
    ) -> None:
        self._set_display_on = set_display_on
        self._off_delay = off_delay
        self._timer_factory = timer_factory
        self._timer: threading.Timer | None = None
        self._generation = 0  # bumped on every cancel so a stale timer can't fire
        self._lock = threading.Lock()

    def apply(self, state_value: str) -> None:
        """React to a sensor state: on now when occupied, off after the delay when clear.

        Other states (unavailable/unknown) leave the display and any pending
        turn-off untouched, so a flaky sensor never blanks or wakes the deck.
        """
        s = (state_value or "").lower()
        if s == "on":
            self._cancel()
            self._set_display_on(True)
        elif s == "off":
            self._schedule_off()

    def stop_following(self) -> None:
        """No sensor any more: drop any pending turn-off and keep the display on."""
        self._cancel()
        self._set_display_on(True)

    def _schedule_off(self) -> None:
        with self._lock:
            if self._timer is not None:  # already counting down since the first "off"
                return
            if self._off_delay <= 0:
                timer = None
            else:
                gen = self._generation
                timer = self._timer_factory(self._off_delay, lambda: self._fire(gen))
                timer.daemon = True
                self._timer = timer
        if timer is None:
            self._set_display_on(False)
        else:
            timer.start()

    def _fire(self, generation: int) -> None:
        with self._lock:
            if generation != self._generation:  # cancelled after it had already started firing
                return
            self._timer = None
        self._set_display_on(False)

    def _cancel(self) -> None:
        with self._lock:
            timer, self._timer = self._timer, None
            self._generation += 1
        if timer is not None:
            timer.cancel()
