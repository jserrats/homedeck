"""Favorites: pin an entity from its long-press view.

A pinned entity leads its own section of the room (controls, sensor band or
routines page), gets a light pink border on its key, and stays pinned across
restarts via the state file.
"""

import json

import pytest

from homedeck import state
from homedeck.deck import icons
from homedeck.deck import renderer as renderer_mod
from homedeck.deck.renderer import KeyRenderer
from homedeck.export import ExportDisplay
from homedeck.ha.model import DeviceEntity, Room
from homedeck.ui.navigation import ActionKind, Frame, FrameKind, Navigation

requires_assets = pytest.mark.skipif(not icons.META_PATH.exists(), reason="MDI assets not fetched")


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    """Keep the favorites out of the developer's real state file."""
    path = tmp_path / "state.json"
    monkeypatch.setenv("HOMEDECK_STATE_FILE", str(path))
    return path


def _entities():
    return (
        [DeviceEntity(f"light.l{i}", f"L{i}", "light", "on") for i in range(3)]
        + [DeviceEntity(f"sensor.s{i}", f"S{i}", "sensor", "21") for i in range(3)]
        + [DeviceEntity(f"automation.a{i}", f"A{i}", "automation", "on") for i in range(3)]
    )


def _nav(entities=None):
    room = Room("living", "Living", entities=entities if entities is not None else _entities())
    display = ExportDisplay()
    nav = Navigation(display, KeyRenderer(display.key_size), [room], on_service=lambda c: None)
    nav.open_room(room)
    return nav, room


def _entity(room, eid):
    return next(e for e in room.entities if e.entity_id == eid)


def _ids(key_map, domain):
    return [a.entity.entity_id for _, a in sorted(key_map.items())
            if a.kind is ActionKind.ENTITY and a.entity.domain == domain]


def _all_pages(nav):
    """Every page of the current room view, as key maps."""
    pages = [nav._build_key_map()]
    page_key = next((a for a in pages[0].values() if a.kind is ActionKind.PAGE), None)
    for p in range(1, (page_key.data or {}).get("count", 1) if page_key else 1):
        nav.stack[-1].page = p
        pages.append(nav._build_key_map())
    nav.stack[-1].page = 0
    return pages


def _section(nav, domain):
    return [eid for page in _all_pages(nav) for eid in _ids(page, domain)]


# -- ordering -----------------------------------------------------------------

@pytest.mark.parametrize("domain,pinned,expected", [
    ("light", "light.l2", ["light.l2", "light.l0", "light.l1"]),
    ("sensor", "sensor.s1", ["sensor.s1", "sensor.s0", "sensor.s2"]),
    ("automation", "automation.a2", ["automation.a2", "automation.a0", "automation.a1"]),
])
def test_pinning_moves_an_entity_to_the_front_of_its_section(domain, pinned, expected):
    nav, room = _nav()
    nav._toggle_favorite(_entity(room, pinned))
    assert _section(nav, domain) == expected
    # the other sections keep HA's order
    for other in {"light", "sensor", "automation"} - {domain}:
        assert _section(nav, other) == [e.entity_id for e in room.entities if e.domain == other]


def test_several_favorites_keep_their_ha_order():
    nav, room = _nav()
    nav._toggle_favorite(_entity(room, "light.l2"))
    nav._toggle_favorite(_entity(room, "light.l1"))
    assert _section(nav, "light") == ["light.l1", "light.l2", "light.l0"]


def test_flat_fallback_orders_favorites_too():
    nav, room = _nav()
    nav.display.cols = 0
    nav._toggle_favorite(_entity(room, "sensor.s2"))
    ids = [a.entity.entity_id for _, a in sorted(nav._build_key_map().items())
           if a.kind is ActionKind.ENTITY]
    assert ids[:3] == ["light.l0", "light.l1", "light.l2"]
    assert ids[3] == "sensor.s2"


def test_lights_on_folder_ignores_favorites():
    nav, room = _nav()
    nav._toggle_favorite(_entity(room, "light.l2"))
    nav.stack = [Frame(FrameKind.HOME), Frame(FrameKind.ROOM, room=nav.lights_on_room)]
    assert _ids(nav._build_key_map(), "light") == ["light.l0", "light.l1", "light.l2"]


# -- persistence --------------------------------------------------------------

def test_toggling_twice_unpins(isolated_state):
    nav, room = _nav()
    lamp = _entity(room, "light.l1")
    nav._toggle_favorite(lamp)
    assert nav.is_favorite(lamp)
    assert json.loads(isolated_state.read_text())["favorites"] == ["light.l1"]
    nav._toggle_favorite(lamp)
    assert not nav.is_favorite(lamp)
    assert json.loads(isolated_state.read_text())["favorites"] == []


def test_favorites_survive_a_restart_and_keep_other_state():
    state.save({"calendars": ["calendar.home"]})
    nav, room = _nav()
    nav._toggle_favorite(_entity(room, "sensor.s2"))
    assert state.load()["calendars"] == ["calendar.home"]

    fresh, fresh_room = _nav()
    assert fresh.is_favorite(_entity(fresh_room, "sensor.s2"))
    assert _section(fresh, "sensor")[0] == "sensor.s2"


def test_a_malformed_favorites_entry_is_ignored():
    state.save({"favorites": "light.l0"})
    nav, room = _nav()
    assert not nav.is_favorite(_entity(room, "light.l0"))


# -- the Pin tile -------------------------------------------------------------

LONG_PRESS_VIEWS = [
    DeviceEntity("light.lamp", "Lamp", "light", "on"),
    DeviceEntity("lock.door", "Door", "lock", "locked"),
    DeviceEntity("switch.plug", "Plug", "switch", "on"),
    DeviceEntity("sensor.t", "T", "sensor", "21", attributes={"unit_of_measurement": "°C"}),
    DeviceEntity("sensor.washer", "Washer", "sensor", "running"),
    DeviceEntity("timer.tea", "Tea", "timer", "idle"),
    DeviceEntity("climate.hall", "Hall", "climate", "heat", attributes={"temperature": 20}),
    DeviceEntity("fan.ceiling", "Ceiling", "fan", "on", attributes={"percentage": 50}),
    DeviceEntity("automation.wake", "Wake", "automation", "on"),
    DeviceEntity("script.bedtime", "Bedtime", "script", "off"),
    DeviceEntity("cover.blind", "Blind", "cover", "open"),
    DeviceEntity("alarm_control_panel.home", "Alarm", "alarm_control_panel", "disarmed"),
    DeviceEntity("media_player.tv", "TV", "media_player", "playing"),
]


def _pin_key(nav):
    return next(k for k, a in nav.key_map.items()
                if a.kind is ActionKind.MENU_ITEM and a.data["target"] == "favorite")


@pytest.mark.parametrize("entity", LONG_PRESS_VIEWS, ids=lambda e: e.entity_id)
def test_every_long_press_view_offers_pin(entity):
    nav, _ = _nav([entity])
    nav._open_entity_menu(entity)
    view = nav.stack[-1].kind
    assert view is not FrameKind.HISTORY
    key = _pin_key(nav)
    assert nav.key_map[key].data["label"] == "Pin"

    nav.handle_press(key, True)
    assert nav.is_favorite(entity)
    assert nav.stack[-1].kind is view  # stays in the view
    assert nav.key_map[_pin_key(nav)].data["label"] == "Unpin"

    nav.handle_press(_pin_key(nav), True)
    assert not nav.is_favorite(entity)


def test_pin_sits_right_after_history():
    lamp = DeviceEntity("light.lamp", "Lamp", "light", "on")
    nav, _ = _nav([lamp])
    nav._open_entity_menu(lamp)
    targets = [a.data["target"] for _, a in sorted(nav.key_map.items()) if a.kind is ActionKind.MENU_ITEM]
    assert targets[-2:] == ["history", "favorite"]


def test_media_pin_sits_under_history_in_the_nav_column():
    tv = DeviceEntity("media_player.tv", "TV", "media_player", "playing")
    nav, _ = _nav([tv])
    nav._open_entity_menu(tv)
    cols = nav.display.cols
    assert nav.key_map[cols + 3].data["target"] == "history"
    assert nav.key_map[2 * cols + 3].data["target"] == "favorite"


# -- rendering ----------------------------------------------------------------

def _edge_is_pink(img):
    w, h = img.size
    return all(img.getpixel(p) == renderer_mod.FAVORITE_BORDER
               for p in [(2, h // 2), (w - 3, h // 2), (w // 2, 2), (w // 2, h - 3)])


@requires_assets
def test_device_favorite_draws_a_pink_border():
    r = KeyRenderer((96, 96))
    lamp = DeviceEntity("light.lamp", "Lamp", "light", "on")
    img = r.device(lamp, favorite=True)
    assert _edge_is_pink(img)
    assert img.getpixel((2, 2)) != renderer_mod.FAVORITE_BORDER  # rounded corner, like the key
    assert not _edge_is_pink(r.device(lamp))


@requires_assets
def test_media_device_favorite_draws_a_pink_border():
    from PIL import Image

    r = KeyRenderer((96, 96))
    tv = DeviceEntity("media_player.tv", "TV", "media_player", "playing")
    art = Image.new("RGB", (64, 64), (10, 80, 10))
    assert _edge_is_pink(r.media_device(tv, favorite=True))
    assert _edge_is_pink(r.media_device(tv, art, favorite=True))
    assert not _edge_is_pink(r.media_device(tv, art))


@requires_assets
def test_border_only_in_room_views():
    nav, room = _nav()
    lamp = _entity(room, "light.l0")
    nav._toggle_favorite(lamp)
    key = next(k for k, a in nav.key_map.items() if a.kind is ActionKind.ENTITY and a.entity is lamp)
    assert _edge_is_pink(nav.display.images[key])

    nav.stack = [Frame(FrameKind.HOME), Frame(FrameKind.ROOM, room=nav.lights_on_room)]
    nav.render()
    key = next(k for k, a in nav.key_map.items() if a.kind is ActionKind.ENTITY and a.entity is lamp)
    assert not _edge_is_pink(nav.display.images[key])
