"""Domain model: rooms (HA areas) populated with their entities.

This module is pure data + logic (no I/O, no rendering, no Stream Deck), so it
is straightforward to unit test. It turns the raw registry/state dictionaries
returned by the WebSocket API into ``Room`` and ``DeviceEntity`` objects.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from ..color import hs_to_rgb, kelvin_to_rgb, scale

# Domains we surface on the deck.
TOGGLE_DOMAINS = frozenset({"light", "switch", "input_boolean", "fan", "cover", "siren"})
# Entities for which "power off the room" has an unambiguous, non-destructive
# meaning. Covers are deliberately absent: powering off a room must not move a
# blind or garage door. Automations/scripts are likewise not room appliances.
POWER_OFF_DOMAINS = frozenset({
    "light", "switch", "input_boolean", "fan", "siren", "climate", "media_player",
})
LOCK_DOMAIN = "lock"  # state-based control + long-press to open
BUTTON_DOMAINS = frozenset({"button", "input_button"})  # momentary press (.press)
TIMER_DOMAIN = "timer"  # shows remaining; press pauses/resumes; long-press opens detail

# Door/window/closure device classes (binary_sensor + door-like covers) that
# should read green when closed and orange when open.
CLOSURE_DEVICE_CLASSES = frozenset({"door", "garage_door", "garage", "gate", "window", "opening"})

# binary_sensor device classes that represent presence/motion.
PRESENCE_DEVICE_CLASSES = frozenset({"motion", "occupancy", "presence", "moving"})

# HA light color modes that carry an actual RGB/HS color (vs color_temp/brightness).
LIGHT_COLOR_MODES = frozenset({"hs", "xy", "rgb", "rgbw", "rgbww", "rgbwww"})

# Warm-white fallback tint for a brightness-only light (no color/temp info).
WARM_WHITE = (255, 210, 160)

# On/off devices that get a clear "off" bar when off (a dim colored light can
# otherwise look like it's on). Covers/locks have their own open/closed colors.
OFF_INDICATOR_DOMAINS = frozenset({"light", "switch", "fan", "input_boolean", "automation"})

# Climate-related domains whose icon reads sky-blue (not the amber "on") when active.
CLIMATE_DOMAINS = frozenset({"fan", "climate"})

MEDIA_PLAYER_DOMAIN = "media_player"

# media_player supported_features bits (MediaPlayerEntityFeature) we act on.
MEDIA_PAUSE = 1
MEDIA_VOLUME_SET = 4
MEDIA_VOLUME_MUTE = 8
MEDIA_PREVIOUS_TRACK = 16
MEDIA_NEXT_TRACK = 32
MEDIA_VOLUME_STEP = 1024
MEDIA_STOP = 4096

# Cameras: a press opens a live view of their snapshot (entity_picture).
CAMERA_DOMAIN = "camera"

# Sirens: sounding or quiet. They join the alarm panels in the Security folder.
SIREN_DOMAIN = "siren"

ALARM_DOMAIN = "alarm_control_panel"

# alarm_control_panel supported_features bits (AlarmControlPanelEntityFeature).
ALARM_ARM_HOME = 1
ALARM_ARM_AWAY = 2
ALARM_ARM_NIGHT = 4
ALARM_ARM_VACATION = 32

# Automations: state on/off = enabled/disabled; a press toggles that, a long
# press can run them (automation.trigger).
AUTOMATION_DOMAIN = "automation"

# Scripts: a sequence you run on demand (state on = a run is in progress). They
# share the automations' page — both are "run this" rather than a device.
SCRIPT_DOMAIN = "script"

# Domains whose long-press opens a state-history / logbook view.
HISTORY_DOMAINS = frozenset({"switch", "binary_sensor"})
DISPLAY_DOMAINS = frozenset({"sensor", "binary_sensor", "climate"})
CONTROLLABLE_DOMAINS = (
    TOGGLE_DOMAINS | {LOCK_DOMAIN} | BUTTON_DOMAINS | {TIMER_DOMAIN}
    | {"climate", MEDIA_PLAYER_DOMAIN, ALARM_DOMAIN, AUTOMATION_DOMAIN, SCRIPT_DOMAIN, CAMERA_DOMAIN}
)
IN_SCOPE_DOMAINS = CONTROLLABLE_DOMAINS | DISPLAY_DOMAINS

# Entity categories that HA tucks away (not shown as primary controls in the UI).
HIDDEN_ENTITY_CATEGORIES = frozenset({"config", "diagnostic"})

# States that mean "the entity is currently active/on".
ON_STATES = frozenset({"on", "open", "opening", "home", "playing", "heat", "cool", "auto"})
OFF_STATES = frozenset({"off", "closed", "closing", "not_home", "idle", "standby"})
UNAVAILABLE_STATES = frozenset({"unavailable", "unknown", "none", ""})


class Status(Enum):
    """Visual status used to pick a key color."""

    ON = "on"                    # lights/switches/etc. active (accent)
    OFF = "off"                  # inactive / neutral
    UNAVAILABLE = "unavailable"  # unavailable or error (e.g. a jammed lock)
    SECURE = "secure"            # locked, or a closed door/window (green)
    OPEN = "open"                # an open door/window/closure (orange)
    PENDING = "pending"          # a transitional state, e.g. locking/unlocking/opening


def domain_of(entity_id: str) -> str:
    return entity_id.split(".", 1)[0]


def _parse_hms(value) -> int | None:
    """Parse a HA duration like 'H:MM:SS' (or 'MM:SS') into whole seconds."""
    if not value:
        return None
    try:
        parts = [int(p) for p in str(value).split(":")]
    except ValueError:
        return None
    if len(parts) == 3:
        h, m, s = parts
    elif len(parts) == 2:
        h, (m, s) = 0, parts
    elif len(parts) == 1:
        return parts[0]
    else:
        return None
    return h * 3600 + m * 60 + s


def format_duration(seconds: float | None) -> str:
    """Format seconds as 'M:SS' (or 'H:MM:SS' when >= 1h); '—' if unknown."""
    if seconds is None:
        return "—"
    s = max(0, int(seconds))
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def _parse_iso_datetime(value: object) -> datetime | None:
    """Parse an ISO-8601 datetime/date string (e.g. HA timestamp sensors), else None."""
    try:
        text = str(value).strip().replace("Z", "+00:00")
    except (TypeError, ValueError):
        return None
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def humanize_datetime(dt: datetime, now: float | None = None) -> str | None:
    """A compact, human relative time for a timestamp: 'now', '5m ago', 'in 2h',
    '3d ago'. Handles past and future; None if the datetime can't be placed.

    Rounds to the nearest unit (with moment.js-style thresholds) so a value a hair
    under a boundary — or a future 'next X' sensor — doesn't read an hour short.
    """
    reference = now if now is not None else time.time()
    try:
        target = dt.timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    delta = target - reference
    magnitude = abs(delta)
    if magnitude < 45:
        return "now"
    if magnitude < 45 * 60:
        value, unit = round(magnitude / 60), "m"
    elif magnitude < 22 * 3600:
        value, unit = round(magnitude / 3600), "h"
    else:
        value, unit = round(magnitude / 86400), "d"
    return f"{value}{unit} ago" if delta < 0 else f"in {value}{unit}"


# Most decimal places to show on a key; HA's own display precision isn't in the
# state, so we just trim float noise (e.g. 78.40000000001 -> 78.4).
MAX_DECIMALS = 2


def _format_number(raw: object) -> str:
    """Render a numeric state cleanly; pass non-numeric states through.

    Integers stay integers; floats are rounded to ``MAX_DECIMALS`` with trailing
    zeros stripped. This removes the long binary-float tails HA sometimes emits.
    """
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return str(raw)
    if value.is_integer():
        return str(int(value))
    text = f"{round(value, MAX_DECIMALS):.{MAX_DECIMALS}f}".rstrip("0").rstrip(".")
    return text


def _with_unit(value: str, unit: str) -> str:
    """Join value and unit; space-separated except for percent, like the HA UI."""
    if not unit:
        return value
    if unit == "%":
        return f"{value}{unit}"
    return f"{value} {unit}"


@dataclass
class DeviceEntity:
    entity_id: str
    name: str
    domain: str
    state: str
    attributes: dict = field(default_factory=dict)
    device_class: str | None = None

    @property
    def is_controllable(self) -> bool:
        return self.domain in CONTROLLABLE_DOMAINS

    @property
    def is_toggleable(self) -> bool:
        """Toggled on/off by a single press (light/switch/input_boolean/fan/cover)."""
        return self.domain in TOGGLE_DOMAINS

    @property
    def is_off(self) -> bool:
        """An on/off device (light/switch/fan/input_boolean) that is currently off."""
        return self.domain in OFF_INDICATOR_DOMAINS and self.status is Status.OFF

    @property
    def is_closure(self) -> bool:
        """A door/window/closure entity (binary_sensor or door-like cover)."""
        return self.domain in ("binary_sensor", "cover") and self.device_class in CLOSURE_DEVICE_CLASSES

    @property
    def is_presence(self) -> bool:
        """A motion/occupancy/presence binary_sensor."""
        return self.domain == "binary_sensor" and self.device_class in PRESENCE_DEVICE_CLASSES

    @property
    def is_siren(self) -> bool:
        """A siren (shown in the Security folder; a press sounds or silences it)."""
        return self.domain == SIREN_DOMAIN

    @property
    def is_automation(self) -> bool:
        """An automation (its own page at the end of the room it belongs to)."""
        return self.domain == AUTOMATION_DOMAIN

    @property
    def is_script(self) -> bool:
        """A script: a press runs it, and it shares the automations' page."""
        return self.domain == SCRIPT_DOMAIN

    @property
    def is_routine(self) -> bool:
        """An automation or a script — what claims a room's last page(s)."""
        return self.is_automation or self.is_script

    @property
    def is_temperature_sensor(self) -> bool:
        """A sensor reporting temperature (shown room-labelled in the Climate folder)."""
        return self.domain == "sensor" and self.device_class == "temperature"

    @property
    def is_climate_entity(self) -> bool:
        """Belongs in the Climate folder: temperature sensor, fan, or thermostat."""
        return self.is_temperature_sensor or self.domain in CLIMATE_DOMAINS

    def closure_open(self) -> bool | None:
        """For closures: True if open, False if closed, None if unknown/transitional.

        HA convention: a closure binary_sensor reads ``on`` = open, ``off`` =
        closed; a cover reads ``open``/``closed``.
        """
        if not self.is_closure:
            return None
        state = (self.state or "").lower()
        if state in UNAVAILABLE_STATES:
            return None
        if self.domain == "cover":
            if state == "closed":
                return False
            if state in ("opening", "closing"):
                return None
            return True  # open
        # binary_sensor
        if state == "on":
            return True
        if state == "off":
            return False
        return None

    @property
    def status(self) -> Status:
        state = (self.state or "").lower()
        if self.domain in BUTTON_DOMAINS:
            # Stateless: always actionable. Its state is a last-pressed timestamp
            # (or "unknown" before the first press), so only flag real outages.
            return Status.UNAVAILABLE if state == "unavailable" else Status.ON
        if self.domain == TIMER_DOMAIN:
            if state in UNAVAILABLE_STATES:
                return Status.UNAVAILABLE
            if state == "active":
                return Status.ON
            if state == "paused":
                return Status.PENDING
            return Status.OFF  # idle
        if self.domain == LOCK_DOMAIN:
            # Locked = secure (green); in transition = pending; jammed = alert;
            # unlocked/open = neutral.
            if state in UNAVAILABLE_STATES or state == "jammed":
                return Status.UNAVAILABLE
            if state in ("locking", "unlocking", "opening"):
                return Status.PENDING
            if state == "locked":
                return Status.SECURE
            return Status.OFF
        if self.domain == MEDIA_PLAYER_DOMAIN:
            if state in UNAVAILABLE_STATES:
                return Status.UNAVAILABLE
            if state == "playing":
                return Status.ON
            if state in ("paused", "buffering"):
                return Status.PENDING
            return Status.OFF  # idle / off / standby / on
        if self.domain == CAMERA_DOMAIN:
            if state in UNAVAILABLE_STATES:
                return Status.UNAVAILABLE
            return Status.ON if state in ("recording", "streaming") else Status.OFF  # idle
        if self.domain == ALARM_DOMAIN:
            if state in UNAVAILABLE_STATES:
                return Status.UNAVAILABLE
            if state == "triggered":
                return Status.OPEN       # alarming (orange)
            if state in ("arming", "pending"):
                return Status.PENDING    # exit/entry countdown (yellow)
            if state.startswith("armed"):
                return Status.SECURE     # armed (green)
            return Status.OFF            # disarmed
        if self.domain == SIREN_DOMAIN:
            # Sounding is an alert, so it borrows the alarm's orange rather than
            # the plain "on" amber; quiet is the resting state (neutral).
            if state in UNAVAILABLE_STATES:
                return Status.UNAVAILABLE
            return Status.OPEN if state == "on" else Status.OFF
        if self.domain == "cover":
            # All covers: closed = green, open = orange, moving = pending.
            if state in UNAVAILABLE_STATES:
                return Status.UNAVAILABLE
            if state in ("opening", "closing"):
                return Status.PENDING
            return Status.SECURE if state == "closed" else Status.OPEN
        if self.is_closure:
            # Doors/windows/closures: closed = secure (green), open = orange.
            if state in UNAVAILABLE_STATES:
                return Status.UNAVAILABLE
            if self.domain == "cover" and state in ("opening", "closing"):
                return Status.PENDING
            opened = self.closure_open()
            if opened is True:
                return Status.OPEN
            if opened is False:
                return Status.SECURE
            return Status.OFF
        if state in UNAVAILABLE_STATES:
            return Status.UNAVAILABLE
        if state in OFF_STATES:
            return Status.OFF
        if state in ON_STATES:
            return Status.ON
        # Numeric/text sensors: treat as informational ("off" palette = neutral).
        return Status.OFF

    @property
    def explicit_icon(self) -> str | None:
        return self.attributes.get("icon")

    def _sensor_datetime(self) -> datetime | None:
        """A timestamp/date sensor's value as a datetime, else None.

        Accepts any sensor whose ``device_class`` is timestamp/date, or whose
        value is a full ISO datetime (contains a ``T``) — so a plain sensor that
        holds e.g. ``2026-07-23T14:49:00+00:00`` is still recognised.
        """
        if self.domain != "sensor":
            return None
        dt = _parse_iso_datetime(self.state)
        if dt is None:
            return None
        if (self.device_class or "").lower() in ("timestamp", "date") or "T" in str(self.state):
            return dt
        return None

    def display_value(self) -> str | None:
        """The text shown as the key's main value (sensors/climate), else None.

        Read-only entities show their current reading, with numbers cleaned up
        (float noise stripped) and the unit spaced like the HA UI (e.g.
        "78.4 cm"); a few controllable types have a reading worth the same
        treatment (a timer's remaining time, when an automation or script
        last ran).
        Everything else shows only its name + colored icon.
        """
        if self.domain == TIMER_DOMAIN:
            return format_duration(self.remaining_seconds())
        if self.domain in (AUTOMATION_DOMAIN, SCRIPT_DOMAIN):
            if self.status is Status.UNAVAILABLE:
                return "—"  # no attributes to read a last-run time from
            if self.script_is_running:
                return "Running"
            dt = self.last_triggered
            if dt is None:
                return "Never"
            return humanize_datetime(dt) or "Never"
        if self.domain == "sensor":
            if self.status is Status.UNAVAILABLE:
                return "—"
            dt = self._sensor_datetime()
            if dt is not None:  # a timestamp/date sensor -> human relative time
                human = humanize_datetime(dt)
                if human is not None:
                    return human
            unit = self.attributes.get("unit_of_measurement", "")
            return _with_unit(_format_number(self.state), unit)
        if self.domain == "climate":
            current = self.attributes.get("current_temperature")
            if current is not None:
                return f"{_format_number(current)}°"
            return self.state
        return None

    def service_call(self) -> tuple[str, str, str, dict] | None:
        """Return (domain, service, entity_id, service_data) for a single press.

        Lights/switches/fans/covers toggle; a lock locks or unlocks depending on
        its current state; sensors/climate are display-only (None).
        """
        if self.domain in TOGGLE_DOMAINS:
            return (self.domain, "toggle", self.entity_id, {})
        if self.domain == LOCK_DOMAIN:
            service = "unlock" if (self.state or "").lower() == "locked" else "lock"
            return (LOCK_DOMAIN, service, self.entity_id, {})
        if self.domain in BUTTON_DOMAINS:
            return (self.domain, "press", self.entity_id, {})
        if self.domain == TIMER_DOMAIN:
            # Pause when running; otherwise start (which also resumes a paused timer).
            service = "pause" if (self.state or "").lower() == "active" else "start"
            return (TIMER_DOMAIN, service, self.entity_id, {})
        if self.domain == AUTOMATION_DOMAIN:
            # Like a switch: a press enables/disables it. Running it is a
            # long-press action (see automation_trigger_call).
            return (AUTOMATION_DOMAIN, "toggle", self.entity_id, {})
        if self.domain == SCRIPT_DOMAIN:
            # A script has nothing to enable or disable, so the press is the run
            # itself; while one is in progress the same press cancels it.
            return self.script_cancel_call() if self.script_is_running else self.script_run_call()
        if self.domain == "climate":
            return self.climate_power_call()
        if self.domain == MEDIA_PLAYER_DOMAIN:
            return (MEDIA_PLAYER_DOMAIN, "media_play_pause", self.entity_id, {})
        if self.domain == ALARM_DOMAIN:
            # Toggle like a lock: arm (preferred mode) when disarmed, else disarm.
            if (self.state or "").lower() == "disarmed":
                return self._alarm_preferred_arm_call()
            return self.alarm_disarm_call()
        return None

    def power_off_call(self) -> tuple[str, str, str, dict] | None:
        """Return the service call used when powering off the entity's room."""
        if self.domain in POWER_OFF_DOMAINS:
            return (self.domain, "turn_off", self.entity_id, {})
        return None

    @property
    def is_timer(self) -> bool:
        return self.domain == TIMER_DOMAIN

    def remaining_seconds(self) -> int | None:
        """Seconds left on a timer: live from finishes_at when active, else the
        remaining attribute (paused) or the configured duration (idle)."""
        attrs = self.attributes
        state = (self.state or "").lower()
        if state == "active":
            finishes_at = attrs.get("finishes_at")
            if finishes_at:
                try:
                    end = datetime.fromisoformat(str(finishes_at).replace("Z", "+00:00")).timestamp()
                    return max(0, int(end - time.time()))
                except ValueError:
                    pass
            return _parse_hms(attrs.get("remaining"))
        if state == "paused":
            return _parse_hms(attrs.get("remaining"))
        return _parse_hms(attrs.get("duration"))  # idle

    def long_press_call(self) -> tuple[str, str, str, dict] | None:
        """Service to run on a long press, or None (e.g. the light grid is not a
        plain service call). Locks open the door/latch (lock.open)."""
        if self.domain == LOCK_DOMAIN:
            return (LOCK_DOMAIN, "open", self.entity_id, {})
        return None

    # -- automations and scripts ---------------------------------------------

    @property
    def last_triggered(self) -> datetime | None:
        """When the automation or script last ran, if it ever has."""
        return _parse_iso_datetime(self.attributes.get("last_triggered"))

    def automation_trigger_call(self) -> tuple[str, str, str, dict]:
        """Run the automation's actions now.

        ``skip_condition`` matches the HA frontend's "Run actions" button: the
        conditions are for the trigger, not for a manual run.
        """
        return (AUTOMATION_DOMAIN, "trigger", self.entity_id, {"skip_condition": True})

    @property
    def script_is_running(self) -> bool:
        """True while the script's sequence is executing."""
        return self.is_script and (self.state or "").lower() == "on"

    def script_run_call(self) -> tuple[str, str, str, dict]:
        """Run the script's sequence now."""
        return (SCRIPT_DOMAIN, "turn_on", self.entity_id, {})

    def script_cancel_call(self) -> tuple[str, str, str, dict]:
        """Stop a run in progress."""
        return (SCRIPT_DOMAIN, "turn_off", self.entity_id, {})

    # -- climate / thermostat -----------------------------------------------

    @property
    def is_climate(self) -> bool:
        return self.domain == "climate"

    @property
    def climate_is_on(self) -> bool:
        """A thermostat that is not off/unavailable (i.e. actively heating/cooling)."""
        state = (self.state or "").lower()
        return state not in OFF_STATES and state not in UNAVAILABLE_STATES

    @property
    def target_temperature(self) -> float | None:
        """The thermostat's single target set-point, if it has one."""
        try:
            return float(self.attributes.get("temperature"))
        except (TypeError, ValueError):
            return None

    @property
    def min_temp(self) -> float:
        try:
            return float(self.attributes.get("min_temp"))
        except (TypeError, ValueError):
            return 7.0

    @property
    def max_temp(self) -> float:
        try:
            return float(self.attributes.get("max_temp"))
        except (TypeError, ValueError):
            return 35.0

    @property
    def preset_modes(self) -> list[str]:
        return [str(m) for m in (self.attributes.get("preset_modes") or [])]

    @property
    def preset_mode(self) -> str | None:
        mode = self.attributes.get("preset_mode")
        return str(mode) if mode else None

    def climate_power_call(self) -> tuple[str, str, str, dict]:
        """Toggle a thermostat on/off (single press)."""
        service = "turn_off" if self.climate_is_on else "turn_on"
        return ("climate", service, self.entity_id, {})

    def climate_set_temperature_call(self, temperature: float) -> tuple[str, str, str, dict]:
        """Set the target temperature, clamped to the thermostat's range."""
        temp = round(max(self.min_temp, min(self.max_temp, temperature)), 2)
        if temp.is_integer():
            temp = int(temp)
        return ("climate", "set_temperature", self.entity_id, {"temperature": temp})

    def climate_set_preset_call(self, preset: str) -> tuple[str, str, str, dict]:
        return ("climate", "set_preset_mode", self.entity_id, {"preset_mode": preset})

    # -- media player -------------------------------------------------------

    @property
    def is_media_player(self) -> bool:
        return self.domain == MEDIA_PLAYER_DOMAIN

    @property
    def is_playing(self) -> bool:
        return self.is_media_player and (self.state or "").lower() in ("playing", "buffering")

    @property
    def media_title(self) -> str | None:
        title = self.attributes.get("media_title")
        return str(title) if title else None

    @property
    def media_subtitle(self) -> str | None:
        """Secondary line: artist, else series/album, else the app/source name."""
        attrs = self.attributes
        for key in ("media_artist", "media_series_title", "media_album_name", "app_name", "source"):
            val = attrs.get(key)
            if val:
                return str(val)
        return None

    @property
    def media_artist(self) -> str | None:
        val = self.attributes.get("media_artist")
        return str(val) if val else None

    @property
    def media_album(self) -> str | None:
        val = self.attributes.get("media_album_name")
        return str(val) if val else None

    @property
    def entity_picture(self) -> str | None:
        """Relative URL of the current media artwork (or camera snapshot), if any."""
        pic = self.attributes.get("entity_picture")
        return str(pic) if pic else None

    @property
    def volume_pct(self) -> int | None:
        try:
            return round(float(self.attributes.get("volume_level")) * 100)
        except (TypeError, ValueError):
            return None

    @property
    def is_muted(self) -> bool:
        return bool(self.attributes.get("is_volume_muted"))

    @property
    def supports_media_previous(self) -> bool:
        return self.is_media_player and bool(self._features() & MEDIA_PREVIOUS_TRACK)

    @property
    def supports_media_next(self) -> bool:
        return self.is_media_player and bool(self._features() & MEDIA_NEXT_TRACK)

    @property
    def supports_media_stop(self) -> bool:
        return self.is_media_player and bool(self._features() & MEDIA_STOP)

    @property
    def supports_volume(self) -> bool:
        return self.is_media_player and bool(self._features() & (MEDIA_VOLUME_SET | MEDIA_VOLUME_STEP))

    @property
    def supports_volume_mute(self) -> bool:
        return self.is_media_player and bool(self._features() & MEDIA_VOLUME_MUTE)

    def media_service_call(self, service: str, data: dict | None = None) -> tuple[str, str, str, dict]:
        return (MEDIA_PLAYER_DOMAIN, service, self.entity_id, data or {})

    def volume_mute_call(self, mute: bool) -> tuple[str, str, str, dict]:
        return self.media_service_call("volume_mute", {"is_volume_muted": mute})

    # -- camera --------------------------------------------------------------

    @property
    def is_camera(self) -> bool:
        return self.domain == CAMERA_DOMAIN

    # -- alarm control panel ------------------------------------------------

    @property
    def is_alarm(self) -> bool:
        return self.domain == ALARM_DOMAIN

    @property
    def is_armed(self) -> bool:
        return self.is_alarm and (self.state or "").lower().startswith("armed")

    @property
    def supports_arm_home(self) -> bool:
        return self.is_alarm and bool(self._features() & ALARM_ARM_HOME)

    @property
    def supports_arm_away(self) -> bool:
        return self.is_alarm and bool(self._features() & ALARM_ARM_AWAY)

    @property
    def supports_arm_night(self) -> bool:
        return self.is_alarm and bool(self._features() & ALARM_ARM_NIGHT)

    @property
    def supports_arm_vacation(self) -> bool:
        return self.is_alarm and bool(self._features() & ALARM_ARM_VACATION)

    def alarm_arm_call(self, mode: str) -> tuple[str, str, str, dict]:
        return (ALARM_DOMAIN, f"alarm_arm_{mode}", self.entity_id, {})

    def alarm_disarm_call(self) -> tuple[str, str, str, dict]:
        return (ALARM_DOMAIN, "alarm_disarm", self.entity_id, {})

    def _alarm_preferred_arm_call(self) -> tuple[str, str, str, dict] | None:
        """The arm mode a single press uses: away > home > night > vacation."""
        if self.supports_arm_away:
            return self.alarm_arm_call("away")
        if self.supports_arm_home:
            return self.alarm_arm_call("home")
        if self.supports_arm_night:
            return self.alarm_arm_call("night")
        if self.supports_arm_vacation:
            return self.alarm_arm_call("vacation")
        return None

    @property
    def supports_dynamic_color(self) -> bool:
        """A light that can dim or change color/temperature (not plain on/off)."""
        if self.domain != "light":
            return False
        modes = set(self.attributes.get("supported_color_modes") or [])
        return bool(modes - {"onoff", None})

    def base_color(self) -> tuple[int, int, int] | None:
        """The light's current color at *full* brightness (no dimming applied).

        None for non-lights, plain on/off lights, or lights that are
        off/unavailable. Falls back to warm white when a dimmable/colour light
        is on but exposes no usable colour/temperature.
        """
        if not self.supports_dynamic_color or self.status is not Status.ON:
            return None

        attrs = self.attributes
        mode = attrs.get("color_mode")
        rgb, hs = attrs.get("rgb_color"), attrs.get("hs_color")
        kelvin, mireds = attrs.get("color_temp_kelvin"), attrs.get("color_temp")

        base: tuple[int, int, int] | None = None
        if mode in LIGHT_COLOR_MODES or (mode is None and (rgb or hs)):
            if rgb:
                base = (int(rgb[0]), int(rgb[1]), int(rgb[2]))
            elif hs:
                base = hs_to_rgb(float(hs[0]), float(hs[1]))
        elif mode == "color_temp" or (mode is None and (kelvin or mireds)):
            if kelvin:
                base = kelvin_to_rgb(int(kelvin))
            elif mireds:
                base = kelvin_to_rgb(round(1_000_000 / int(mireds)))
        return base or WARM_WHITE  # brightness-only, or color info missing

    def icon_color(self) -> tuple[int, int, int] | None:
        """The icon tint reflecting the light's current color/temperature/brightness.

        Returns None to fall back to the status palette — for non-lights, plain
        on/off lights, or lights that are off/unavailable.
        """
        base = self.base_color()
        if base is None:
            return None
        brightness = self.attributes.get("brightness")
        if brightness is not None:
            # Keep a floor so dim lights stay visible on the dark key.
            base = scale(base, max(0.45, int(brightness) / 255))
        return base

    def color_temp_range(self) -> tuple[int, int]:
        """The light's (min, max) color temperature in kelvin (with sane defaults)."""
        return (int(self.attributes.get("min_color_temp_kelvin") or 2000),
                int(self.attributes.get("max_color_temp_kelvin") or 6500))

    @property
    def supports_brightness(self) -> bool:
        """A light that can be dimmed (any color mode beyond plain on/off)."""
        return self.supports_dynamic_color

    @property
    def supports_color_temp(self) -> bool:
        """A light that supports color temperature.

        HA's ``color_temp`` color mode implies brightness support, so its
        presence in ``supported_color_modes`` is enough.
        """
        if self.domain != "light":
            return False
        modes = self.attributes.get("supported_color_modes") or []
        return "color_temp" in modes

    @property
    def supports_rgb_color(self) -> bool:
        """A light that supports full RGB/HS color."""
        if self.domain != "light":
            return False
        modes = set(self.attributes.get("supported_color_modes") or [])
        return bool(modes & LIGHT_COLOR_MODES)

    def _features(self) -> int:
        try:
            return int(self.attributes.get("supported_features") or 0)
        except (TypeError, ValueError):
            return 0

    @property
    def supports_fan_speed(self) -> bool:
        """A fan whose speed can be set (SET_SPEED / PRESET_MODE, or a % attr)."""
        if self.domain != "fan":
            return False
        f = self._features()
        return bool(f & 1 or f & 8 or self.preset_modes or self.attributes.get("percentage") is not None)

    @property
    def supports_cover_position(self) -> bool:
        """A cover that supports SET_POSITION (or reports a current position)."""
        if self.domain != "cover":
            return False
        return bool(self._features() & 4 or self.attributes.get("current_position") is not None)

    def fan_set_percentage_call(self, percentage: int) -> tuple[str, str, str, dict]:
        return ("fan", "set_percentage", self.entity_id, {"percentage": int(percentage)})

    def fan_set_preset_call(self, preset: str) -> tuple[str, str, str, dict]:
        return ("fan", "set_preset_mode", self.entity_id, {"preset_mode": preset})

    def cover_set_position_call(self, position: int) -> tuple[str, str, str, dict]:
        return ("cover", "set_cover_position", self.entity_id, {"position": int(position)})

    @property
    def supports_history(self) -> bool:
        """Switches and binary sensors get a dedicated on/off history palette.

        (Every entity can open a logbook view from its options menu; this flag
        only marks the domains whose logbook is a plain state timeline.)
        """
        return self.domain in HISTORY_DOMAINS

    @property
    def is_numeric_sensor(self) -> bool:
        """A sensor whose reading is a plain number, so it can be plotted.

        Timestamp/date sensors are excluded — they read as "in 2h", not a value.
        An unavailable sensor still counts when it carries a unit, so the Graph
        option doesn't vanish on a momentary dropout.
        """
        if self.domain != "sensor":
            return False
        if self._sensor_datetime() is not None:
            return False
        try:
            float(self.state)
        except (TypeError, ValueError):
            return (self.status is Status.UNAVAILABLE
                    and bool(self.attributes.get("unit_of_measurement")))
        return True

    @property
    def has_long_press(self) -> bool:
        """Every in-scope entity opens a long-press options menu (History at least)."""
        return True

    def update_from_state(self, state: str, attributes: dict | None) -> None:
        self.state = state
        if attributes is not None:
            self.attributes = attributes
            self.device_class = attributes.get("device_class", self.device_class)


@dataclass
class Room:
    area_id: str
    name: str
    icon: str | None = None  # explicit area icon from HA, e.g. "mdi:sofa"
    floor_id: str | None = None  # HA floor this area belongs to, if any
    entities: list[DeviceEntity] = field(default_factory=list)
    is_dynamic: bool = False  # virtual folder whose contents are recomputed live


@dataclass
class Floor:
    floor_id: str
    name: str
    level: int = 0  # HA floor level; used for ordering (ground = 0)
    icon: str | None = None
    rooms: list[Room] = field(default_factory=list)


def _entity_friendly_name(
    entity_id: str,
    reg_name: str | None,
    state_attrs: dict,
    original_name: str | None = None,
    use_state_friendly_name: bool = True,
) -> str:
    """Return the entity name without HA's device-name prefix.

    State ``friendly_name`` can be synthesized by Home Assistant from both the
    device name and the entity name.  Prefer the entity registry's names so the
    displayed label remains entity-only.
    """
    if reg_name:
        return reg_name
    if original_name:
        return original_name
    if use_state_friendly_name:
        fn = state_attrs.get("friendly_name")
        if fn:
            return fn
    return entity_id.split(".", 1)[-1].replace("_", " ").title()


def find_presence_sensors(states: dict[str, dict]) -> list[tuple[str, str]]:
    """Every presence/occupancy ``binary_sensor`` in HA as (entity_id, name), by name.

    Unlike ``build_rooms`` this ignores areas, so sensors not assigned to a
    room are offered too (e.g. when picking the sensor the display follows).
    """
    sensors = [
        (eid, _entity_friendly_name(eid, None, info.get("attributes") or {}))
        for eid, info in states.items()
        if domain_of(eid) == "binary_sensor"
        and (info.get("attributes") or {}).get("device_class") in PRESENCE_DEVICE_CLASSES
    ]
    sensors.sort(key=lambda s: (s[1].lower(), s[0]))
    return sensors


def resolve_area_id(entity_entry: dict, devices_by_id: dict[str, dict]) -> str | None:
    """Effective area for an entity: its own area_id, else its device's area_id."""
    area_id = entity_entry.get("area_id")
    if area_id:
        return area_id
    device_id = entity_entry.get("device_id")
    if device_id:
        device = devices_by_id.get(device_id)
        if device:
            return device.get("area_id")
    return None


def build_rooms(
    areas: list[dict],
    entity_entries: list[dict],
    device_entries: list[dict],
    states_by_id: dict[str, dict],
) -> list[Room]:
    """Assemble rooms from HA registries + current states.

    - Skips hidden/disabled entities, diagnostic/config entities, and
      out-of-scope domains, to mirror what the Home Assistant UI shows.
    - Resolves each entity's area (with device fallback).
    - Sorts rooms alphabetically and entities by name within each room.

    ``states_by_id`` maps entity_id -> {"state": str, "attributes": dict}.
    """
    devices_by_id = {d["id"]: d for d in device_entries if d.get("id")}
    rooms_by_area: dict[str, Room] = {
        a["area_id"]: Room(
            area_id=a["area_id"],
            name=a.get("name") or a["area_id"],
            icon=a.get("icon"),
            floor_id=a.get("floor_id"),
        )
        for a in areas
        if a.get("area_id")
    }

    for entry in entity_entries:
        entity_id = entry.get("entity_id")
        if not entity_id:
            continue
        if entry.get("hidden_by") or entry.get("disabled_by"):
            continue
        if entry.get("entity_category") in HIDDEN_ENTITY_CATEGORIES:
            continue
        domain = domain_of(entity_id)
        if domain not in IN_SCOPE_DOMAINS:
            continue

        area_id = resolve_area_id(entry, devices_by_id)
        room = rooms_by_area.get(area_id) if area_id else None
        if room is None:
            continue

        state_info = states_by_id.get(entity_id, {})
        attrs = state_info.get("attributes", {}) or {}
        device = DeviceEntity(
            entity_id=entity_id,
            name=_entity_friendly_name(
                entity_id, entry.get("name"), attrs, entry.get("original_name"),
                use_state_friendly_name=False,
            ),
            domain=domain,
            state=state_info.get("state", "unavailable"),
            attributes=attrs,
            device_class=attrs.get("device_class") or entry.get("device_class"),
        )
        room.entities.append(device)

    rooms = [r for r in rooms_by_area.values() if r.entities]
    rooms.sort(key=lambda r: r.name.lower())
    for room in rooms:
        room.entities.sort(key=lambda e: e.name.lower())
    return rooms


def group_by_floor(floor_entries: list[dict], rooms: list[Room]) -> tuple[list[Floor], list[Room]]:
    """Distribute rooms into their HA floors.

    Returns ``(floors, unassigned)`` where ``floors`` only includes floors that
    actually contain rooms, ordered by HA floor level then name, and
    ``unassigned`` holds rooms with no (known) floor, ordered by name. When the
    registry is empty (older HA, or no floors configured) ``floors`` is empty
    and every room ends up in ``unassigned`` — callers fall back to a flat list.
    """
    floors_by_id = {
        f["floor_id"]: Floor(
            floor_id=f["floor_id"],
            name=f.get("name") or f["floor_id"],
            level=f.get("level") or 0,
            icon=f.get("icon"),
        )
        for f in floor_entries
        if f.get("floor_id")
    }

    unassigned: list[Room] = []
    for room in rooms:
        floor = floors_by_id.get(room.floor_id) if room.floor_id else None
        if floor is not None:
            floor.rooms.append(room)
        else:
            unassigned.append(room)

    floors = [f for f in floors_by_id.values() if f.rooms]
    floors.sort(key=lambda f: (f.level, f.name.lower()))
    for floor in floors:
        floor.rooms.sort(key=lambda r: r.name.lower())
    unassigned.sort(key=lambda r: r.name.lower())
    return floors, unassigned
