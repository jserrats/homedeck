"""The display turns off only after the sensor has read clear for the grace period."""

from homedeck.occupancy import OccupancyFollower


class FakeTimer:
    def __init__(self, delay, fn):
        self.delay, self.fn = delay, fn
        self.started = self.cancelled = False
        self.daemon = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        self.fn()


def make(delay=30):
    calls, timers = [], []

    def factory(d, fn):
        timers.append(FakeTimer(d, fn))
        return timers[-1]

    return OccupancyFollower(calls.append, off_delay=delay, timer_factory=factory), calls, timers


def test_off_waits_for_the_delay():
    f, calls, timers = make()
    f.apply("off")
    assert calls == []
    assert len(timers) == 1 and timers[0].started and timers[0].delay == 30
    timers[0].fire()
    assert calls == [False]


def test_on_within_the_delay_keeps_the_display_on():
    f, calls, timers = make()
    f.apply("off")
    f.apply("on")
    assert timers[0].cancelled
    timers[0].fire()  # a timer that was already firing when cancelled
    assert calls == [True]


def test_repeated_off_does_not_restart_the_countdown():
    f, calls, timers = make()
    f.apply("off")
    f.apply("off")
    assert len(timers) == 1


def test_stale_timer_cannot_fire_for_a_new_countdown():
    f, calls, timers = make()
    f.apply("off")
    f.apply("on")
    f.apply("off")
    timers[0].fire()  # the cancelled first countdown
    assert calls == [True]
    timers[1].fire()
    assert calls == [True, False]


def test_unavailable_leaves_the_countdown_running():
    f, calls, timers = make()
    f.apply("off")
    f.apply("unavailable")
    assert not timers[0].cancelled
    timers[0].fire()
    assert calls == [False]


def test_stop_following_cancels_and_turns_on():
    f, calls, timers = make()
    f.apply("off")
    f.stop_following()
    timers[0].fire()
    assert calls == [True]


def test_zero_delay_turns_off_at_once():
    f, calls, timers = make(delay=0)
    f.apply("off")
    assert calls == [False] and timers == []
