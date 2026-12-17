from homedeck.deck.renderer import KeyRenderer
from homedeck.export import ExportDisplay
from homedeck.ha.model import DeviceEntity, Room
from homedeck.ui import navigation as nav_mod
from homedeck.ui.navigation import ActionKind, Frame, FrameKind, Navigation


def _navigation(monkeypatch):
    clock = {"t": 100.0}
    monkeypatch.setattr(nav_mod.time, "monotonic", lambda: clock["t"])

    room = Room("living", "Living", entities=[
        DeviceEntity("light.ceiling", "Ceiling", "light", "on"),
        DeviceEntity("switch.tv", "TV", "switch", "on"),
        DeviceEntity("input_boolean.guest", "Guest mode", "input_boolean", "on"),
        DeviceEntity("fan.floor", "Fan", "fan", "on"),
        DeviceEntity("siren.indoor", "Indoor siren", "siren", "on"),
        DeviceEntity("climate.living", "Thermostat", "climate", "heat"),
        DeviceEntity("media_player.speaker", "Speaker", "media_player", "playing"),
        DeviceEntity("cover.blind", "Blind", "cover", "open"),
        DeviceEntity("lock.door", "Door", "lock", "locked"),
        DeviceEntity("automation.evening", "Evening", "automation", "on"),
        DeviceEntity("sensor.temperature", "Temperature", "sensor", "21"),
    ])
    calls = []
    nav = Navigation(
        ExportDisplay(), KeyRenderer((96, 96)), [room], on_service=calls.append,
    )
    nav.stack = [Frame(FrameKind.HOME)]
    nav.key_map = nav._build_key_map()
    key = next(
        key for key, action in nav.key_map.items()
        if action.kind is ActionKind.OPEN_ROOM and action.room is room
    )
    return nav, room, calls, clock, key


def test_tapping_room_opens_it(monkeypatch):
    nav, room, calls, clock, key = _navigation(monkeypatch)
    opened = []
    monkeypatch.setattr(nav, "_push", opened.append)

    nav.handle_press(key, pressed=True)
    clock["t"] += 0.1
    nav.handle_press(key, pressed=False)

    assert calls == []
    assert opened == [Frame(FrameKind.ROOM, room=room)]


def test_holding_room_powers_off_supported_entities(monkeypatch):
    nav, _room, calls, clock, key = _navigation(monkeypatch)
    monkeypatch.setattr(nav, "_restore_key", lambda _key: None)

    nav.handle_press(key, pressed=True)
    clock["t"] += 1.0
    nav.handle_press(key, pressed=False)

    assert calls == [
        ("light", "turn_off", "light.ceiling", {}),
        ("switch", "turn_off", "switch.tv", {}),
        ("input_boolean", "turn_off", "input_boolean.guest", {}),
        ("fan", "turn_off", "fan.floor", {}),
        ("siren", "turn_off", "siren.indoor", {}),
        ("climate", "turn_off", "climate.living", {}),
        ("media_player", "turn_off", "media_player.speaker", {}),
    ]


def test_dynamic_lights_on_folder_still_opens_immediately(monkeypatch):
    nav, _room, calls, _clock, _key = _navigation(monkeypatch)
    opened = []
    monkeypatch.setattr(nav, "_push", opened.append)
    dynamic_key = next(
        key for key, action in nav.key_map.items()
        if action.kind is ActionKind.OPEN_ROOM and action.room.is_dynamic
    )

    nav.handle_press(dynamic_key, pressed=True)

    assert calls == []
    assert opened == [Frame(FrameKind.ROOM, room=nav.lights_on_room)]
