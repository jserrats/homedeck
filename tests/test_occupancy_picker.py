"""Settings > Presence: pick which presence sensor the display follows."""

import json

import pytest

from homedeck import state
from homedeck.deck import icons
from homedeck.deck.renderer import KeyRenderer
from homedeck.export import ExportDisplay
from homedeck.ha.model import DeviceEntity, Room, find_presence_sensors
from homedeck.ui.navigation import ActionKind, Frame, FrameKind, Navigation

requires_assets = pytest.mark.skipif(not icons.META_PATH.exists(), reason="MDI assets not fetched")


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    monkeypatch.setenv("HOMEDECK_STATE_FILE", str(path))
    return path


def _sensors(n):
    return [(f"binary_sensor.s{i:02d}", f"Sensor {i:02d}") for i in range(n)]


def _nav(sensors, occupancy_entity=None, followed=None):
    room = Room("office", "Office", entities=[
        DeviceEntity("binary_sensor.office_occ", "Office Occupancy", "binary_sensor", "on",
                     attributes={"device_class": "occupancy"}, device_class="occupancy"),
    ])
    display = ExportDisplay()
    nav = Navigation(
        display, KeyRenderer(display.key_size), [room], on_service=lambda c: None,
        on_presence_sensors=lambda: sensors,
        on_occupancy=(followed.append if followed is not None else None),
        occupancy_entity=occupancy_entity,
    )
    nav.stack = [Frame(FrameKind.HOME), Frame(FrameKind.SETTINGS)]
    nav.render()
    return nav


def _press(nav, key):
    nav.handle_press(key, True)
    nav.handle_press(key, False)


def _presence_key(nav):
    return next(k for k, a in nav.key_map.items()
                if a.kind is ActionKind.SETTINGS_ITEM and a.data["action"] == "occupancy")


def _choices(nav):
    return {k: a for k, a in nav.key_map.items() if a.kind is ActionKind.OCCUPANCY_CHOICE}


def test_find_presence_sensors_filters_and_sorts():
    states = {
        "binary_sensor.b": {"state": "off", "attributes": {"device_class": "motion", "friendly_name": "Hall"}},
        "binary_sensor.a": {"state": "on", "attributes": {"device_class": "occupancy", "friendly_name": "Bed"}},
        "binary_sensor.door": {"state": "off", "attributes": {"device_class": "door"}},
        "sensor.motion": {"state": "1", "attributes": {"device_class": "motion"}},
    }
    assert find_presence_sensors(states) == [("binary_sensor.a", "Bed"), ("binary_sensor.b", "Hall")]


def test_settings_tile_names_the_followed_sensor():
    nav = _nav(_sensors(2), occupancy_entity="binary_sensor.office_occ")
    assert nav.key_map[_presence_key(nav)].data["label"] == "Presence\nOffice Occupancy"
    nav = _nav(_sensors(2))
    assert nav.key_map[_presence_key(nav)].data["label"] == "Presence\nNone"


def test_picker_lists_sensors_and_highlights_the_selected_one():
    nav = _nav(_sensors(3), occupancy_entity="binary_sensor.s01")
    _press(nav, _presence_key(nav))
    assert nav.stack[-1].kind is FrameKind.OCCUPANCY_PICKER
    assert nav.key_map[0].kind is ActionKind.BACK
    choices = _choices(nav)
    assert choices[1].data["entity_id"] is None  # the "None" (clear) button
    assert [a.data["entity_id"] for k, a in sorted(choices.items()) if k != 1] == [
        "binary_sensor.s00", "binary_sensor.s01", "binary_sensor.s02"]
    active = [a.data["entity_id"] for a in choices.values() if a.data["active"]]
    assert active == ["binary_sensor.s01"]


def test_none_is_highlighted_when_nothing_is_followed():
    nav = _nav(_sensors(2))
    _press(nav, _presence_key(nav))
    active = [a.data["entity_id"] for a in _choices(nav).values() if a.data["active"]]
    assert active == [None]


def test_picker_paginates_and_keeps_back_and_none_on_every_page():
    nav = _nav(_sensors(60))
    _press(nav, _presence_key(nav))
    first = {a.data["entity_id"] for a in _choices(nav).values()}
    next_key = next(k for k, a in nav.key_map.items() if a.kind is ActionKind.PAGE and a.delta == 1)
    _press(nav, next_key)
    assert nav.key_map[0].kind is ActionKind.BACK
    assert nav.key_map[1].data["entity_id"] is None
    second = {a.data["entity_id"] for a in _choices(nav).values()}
    assert (first & second) == {None}  # only the fixed None tile repeats
    assert len(first | second) > 30


def test_selecting_a_sensor_applies_persists_and_returns(isolated_state):
    followed = []
    nav = _nav(_sensors(3), followed=followed)
    _press(nav, _presence_key(nav))
    key = next(k for k, a in _choices(nav).items() if a.data["entity_id"] == "binary_sensor.s02")
    _press(nav, key)
    assert followed == ["binary_sensor.s02"]
    assert nav.occupancy_entity == "binary_sensor.s02"
    assert json.loads(isolated_state.read_text())["occupancy_entity"] == "binary_sensor.s02"
    assert nav.stack[-1].kind is FrameKind.SETTINGS
    # the sensor isn't in any room, so the tile uses the name learned in the picker
    assert nav.key_map[_presence_key(nav)].data["label"] == "Presence\nSensor 02"


def test_none_clears_the_selection(isolated_state):
    followed = []
    nav = _nav(_sensors(3), occupancy_entity="binary_sensor.s00", followed=followed)
    _press(nav, _presence_key(nav))
    _press(nav, 1)  # None
    assert followed == [None]
    assert nav.occupancy_entity is None
    assert state.load()["occupancy_entity"] is None
    assert nav.stack[-1].kind is FrameKind.SETTINGS


def test_back_leaves_the_selection_untouched(isolated_state):
    followed = []
    nav = _nav(_sensors(3), occupancy_entity="binary_sensor.s00", followed=followed)
    _press(nav, _presence_key(nav))
    _press(nav, 0)  # Back
    assert followed == [] and nav.occupancy_entity == "binary_sensor.s00"
    assert not isolated_state.exists()


def test_falls_back_to_room_sensors_when_listing_fails():
    def boom():
        raise RuntimeError("HA down")

    display = ExportDisplay()
    room = Room("office", "Office", entities=[
        DeviceEntity("binary_sensor.office_occ", "Office Occupancy", "binary_sensor", "on",
                     attributes={"device_class": "occupancy"}, device_class="occupancy"),
    ])
    nav = Navigation(display, KeyRenderer(display.key_size), [room], on_service=lambda c: None,
                     on_presence_sensors=boom)
    assert nav._presence_sensors() == [("binary_sensor.office_occ", "Office Occupancy")]


@requires_assets
def test_picker_renders():
    nav = _nav(_sensors(40), occupancy_entity="binary_sensor.s03")
    _press(nav, _presence_key(nav))  # render() draws every key; must not raise
