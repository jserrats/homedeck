import io
import time as _t

import pytest
from PIL import Image

from homedeck.deck import icons
from homedeck.deck.renderer import KeyRenderer
from homedeck.export import ExportDisplay
from homedeck.ha.model import IN_SCOPE_DOMAINS, DeviceEntity, Room, Status
from homedeck.ui import navigation as nav_mod
from homedeck.ui.navigation import ActionKind, Frame, FrameKind, Navigation

requires_assets = pytest.mark.skipif(not icons.META_PATH.exists(), reason="MDI assets not fetched")

PICTURE = "/api/camera_proxy/camera.door?token=x"


def _camera(state="idle", **attrs):
    base = {"entity_picture": PICTURE}
    base.update(attrs)
    return DeviceEntity("camera.door", "Front Door", "camera", state, attributes=base)


def _png(color=(200, 30, 30), size=(160, 90)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _nav(camera, on_media_image=None, display=None):
    room = Room("hall", "Hall", entities=[camera])
    display = display or ExportDisplay()
    nav = Navigation(display, KeyRenderer(display.key_size), [room],
                     on_service=lambda c: None, on_logbook=lambda e: [], on_media_image=on_media_image)
    return nav, room


def _wait_for(predicate):
    for _ in range(100):
        if predicate():
            return True
        _t.sleep(0.02)
    return False


# -- model --------------------------------------------------------------------

def test_camera_in_scope_and_sits_among_controls():
    assert "camera" in IN_SCOPE_DOMAINS
    cam = _camera()
    assert cam.is_camera and cam.is_controllable
    assert cam.service_call() is None  # nothing to fire: a press opens the view
    assert cam.entity_picture == PICTURE


@pytest.mark.parametrize("state,status", [
    ("idle", Status.OFF),
    ("streaming", Status.ON),
    ("recording", Status.ON),
    ("unavailable", Status.UNAVAILABLE),
])
def test_camera_status(state, status):
    assert _camera(state).status is status


def test_camera_icon():
    cam = _camera()
    assert icons.resolve_icon_name(cam.domain, cam.device_class, cam.explicit_icon, state=cam.state) == "cctv"


# -- navigation ---------------------------------------------------------------

@requires_assets
@pytest.mark.parametrize("hold", [0.1, 1.0])
def test_short_and_long_press_open_the_camera(monkeypatch, hold):
    clock = {"t": 100.0}
    monkeypatch.setattr(nav_mod.time, "monotonic", lambda: clock["t"])
    calls = []
    cam = _camera()
    nav, room = _nav(cam)
    nav.on_service = calls.append
    nav.stack = [Frame(FrameKind.HOME), Frame(FrameKind.ROOM, room=room)]
    nav.key_map = nav._build_key_map()
    key = next(k for k, a in nav.key_map.items() if a.kind is ActionKind.ENTITY)
    nav.handle_press(key, True)
    clock["t"] += hold
    nav.handle_press(key, False)
    assert nav.stack[-1].kind is FrameKind.CAMERA
    assert calls == []


def test_landscape_view_fills_all_but_the_nav_column():
    cam = _camera()
    nav, _ = _nav(cam)
    nav.stack = [Frame(FrameKind.HOME), Frame(FrameKind.CAMERA, entity=cam)]
    view = nav._build_key_map()
    cells = {k: a.data for k, a in view.items() if a.kind is ActionKind.CAMERA_VIEW}
    assert sorted(cells) == [r * 8 + c for r in range(4) for c in range(1, 8)]  # 7x4 block on the 8x4 grid
    assert all(d["size"] == [7, 4] for d in cells.values())
    assert cells[1]["cell"] == [0, 0] and cells[31]["cell"] == [3, 6]
    assert view[0].kind is ActionKind.BACK
    assert view[8].data["target"] == "history" and view[16].data["target"] == "favorite"


def test_portrait_view_puts_nav_under_the_picture():
    cam = _camera()
    nav, _ = _nav(cam, display=ExportDisplay(key_count=32, cols=4))
    nav.stack = [Frame(FrameKind.HOME), Frame(FrameKind.CAMERA, entity=cam)]
    view = nav._build_key_map()
    cells = sorted(k for k, a in view.items() if a.kind is ActionKind.CAMERA_VIEW)
    assert cells == list(range(12))  # 4 wide x 3 tall
    assert view[12].kind is ActionKind.BACK
    assert [view[13].data["target"], view[14].data["target"]] == ["history", "favorite"]


def test_camera_cells_are_not_interactive():
    calls = []
    cam = _camera()
    nav, _ = _nav(cam)
    nav.on_service = calls.append
    nav.stack = [Frame(FrameKind.HOME), Frame(FrameKind.CAMERA, entity=cam)]
    nav.key_map = nav._build_key_map()
    nav.handle_press(1, True)
    assert calls == [] and nav.stack[-1].kind is FrameKind.CAMERA


# -- snapshots (best-effort) ----------------------------------------------------

@requires_assets
def test_snapshot_shown_on_the_room_tile():
    fetched = []
    cam = _camera()
    nav, room = _nav(cam, on_media_image=lambda url: fetched.append(url) or _png())
    nav.stack = [Frame(FrameKind.HOME), Frame(FrameKind.ROOM, room=room)]
    nav.render()  # first render: nothing cached -> plain tile, fetch scheduled
    assert _wait_for(lambda: "camera.door" in nav._camera_snapshots)
    assert fetched == [PICTURE]
    snapshot = nav._camera_snapshots["camera.door"]
    assert nav.renderer.camera_device(cam, snapshot).tobytes() != nav.renderer.camera_device(cam, None).tobytes()
    key = next(k for k, a in nav.key_map.items() if a.kind is ActionKind.ENTITY)
    assert _wait_for(lambda: nav.display.images[key].tobytes()
                     == nav.renderer.camera_device(cam, snapshot).tobytes())  # redrawn once it landed


@requires_assets
def test_snapshot_refetched_once_stale(monkeypatch):
    clock = {"t": 100.0}
    monkeypatch.setattr(nav_mod.time, "monotonic", lambda: clock["t"])
    fetched = []
    cam = _camera()
    nav, _ = _nav(cam, on_media_image=lambda url: fetched.append(url) or _png())
    nav.stack = [Frame(FrameKind.HOME), Frame(FrameKind.CAMERA, entity=cam)]
    nav.render()
    assert _wait_for(lambda: "camera.door" in nav._camera_snapshots and not nav._camera_inflight)
    assert len(fetched) == 1  # the whole mosaic shares one fetch
    nav.tick()
    assert len(fetched) == 1  # still fresh
    clock["t"] += nav_mod.CAMERA_LIVE_S
    nav.tick()
    assert _wait_for(lambda: len(fetched) == 2 and not nav._camera_inflight)


def test_no_snapshot_fetch_without_callback():
    cam = _camera()
    nav, _ = _nav(cam)  # no on_media_image
    assert nav._camera_snapshot(cam, 0) is None


def test_camera_view_cuts_the_snapshot_into_keys():
    r = KeyRenderer((96, 96))
    cam = _camera()
    snapshot = Image.new("RGB", (1600, 900), (10, 200, 10))
    view = r.camera_view(cam, snapshot, 7, 4)
    assert view.size == (7 * 96, 4 * 96)
    tile = r.camera_tile(view, (1, 3))
    assert tile.size == (96, 96)
    assert tile.getpixel((48, 48)) == (10, 200, 10)
