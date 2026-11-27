"""With no key pressed for the idle timeout, the deck returns to the home screen."""

from homedeck.deck.renderer import KeyRenderer
from homedeck.export import ExportDisplay
from homedeck.ha.model import DeviceEntity, Room
from homedeck.ui import navigation as nav_mod
from homedeck.ui.navigation import Frame, FrameKind, Navigation


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _nav(monkeypatch, idle=300):
    clock = Clock()
    monkeypatch.setattr(nav_mod.time, "monotonic", clock)
    room = Room("living", "Living", entities=[DeviceEntity("light.l", "L", "light", "on")])
    display = ExportDisplay()
    nav = Navigation(display, KeyRenderer(display.key_size), [room],
                     on_service=lambda c: None, idle_home_s=idle)
    nav.open_room(room)
    return nav, clock


def test_returns_home_after_the_timeout(monkeypatch):
    nav, clock = _nav(monkeypatch)
    clock.now += 299
    nav.tick()
    assert nav.stack[-1].kind is FrameKind.ROOM
    clock.now += 1
    nav.tick()
    assert [f.kind for f in nav.stack] == [FrameKind.HOME]


def test_a_key_press_restarts_the_countdown(monkeypatch):
    nav, clock = _nav(monkeypatch)
    clock.now += 200
    nav.handle_press(99, True)   # unmapped key: still counts as activity
    nav.handle_press(99, False)
    clock.now += 200
    nav.tick()
    assert nav.stack[-1].kind is FrameKind.ROOM


def test_a_later_home_page_resets_to_the_first(monkeypatch):
    nav, clock = _nav(monkeypatch)
    nav.stack = [Frame(FrameKind.HOME, page=1)]
    clock.now += 300
    nav.tick()
    assert nav.stack[0].page == 0


def test_zero_disables_it(monkeypatch):
    nav, clock = _nav(monkeypatch, idle=0)
    clock.now += 10_000
    nav.tick()
    assert nav.stack[-1].kind is FrameKind.ROOM
