"""Optional owner session. Live video never depends on this extra connection."""

import asyncio
from collections import deque
from copy import deepcopy
from datetime import UTC, datetime
import logging
from time import monotonic

from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .paired import load_profile

_LOGGER = logging.getLogger(__name__)
_ACTIVITY_INTERVAL = 3600
_REPORT_DELAY = 10
_PICTURE_DELAY = 20
_LISTENER_RETRIES = (30, 120, 600)
CODES = ("154", "156", "1007", "114", "115", "116", "140", "104", "105", "150", "151", "106", "108", "173", "174", "224", "207", "208", "211")
# Only the deliberately supported controls may write vendor properties.
ALARM_CODES = ("182", "183", "231", "152")
BASIC_FLAGS = {"102": "flp", "103": "led", "202": "flk"}
REQUESTS = {
    "Image rotation": ("102", {"Off": 0, "On": 1}),
    "Status indicator": ("103", {"Off": 0, "On": 1}),
    "Anti-flicker": ("202", {"Off": 0, "50 Hz": 1, "60 Hz": 2, "Auto": 3}),
    "Alarm duration": ("325", {"10 seconds": 0, "20 seconds": 1, "30 seconds": 2, "Keep on": 3}),
    "Sound and light alarm": ("182", {"Off": 0, "On": 1}),
    "Alarm method": ("183", {"Audio": 0, "Light": 1, "Both": 2}),
    "Alarm tone": ("231", {"Audio 1": 1, "Audio 2": 2, "Audio 3": 3}),
    # MotionActivity uses bit 6 first, then bits 0–5. Values are codes, not minutes.
    "Alarm interval": ("178", {"30 seconds": 6, "Off": 0, "1 minute": 1,
                               "2 minutes": 2, "3 minutes": 3, "5 minutes": 4, "10 minutes": 5}),
    "Alarm work mode": ("201", {"Power Saving": 0, "Performance": 1, "Custom": 2}),
    "PIR sensitivity": ("151", {str(n): n for n in range(1, 11)}),
    "SD recording length": ("105", {"10 seconds": 5, "20 seconds": 3}),
    "SD recording": ("140", {"Off": 0, "On": 1}),
    "Motion detection": ("106", {"Off": 0, "On": 1}),
    "Human detection": ("108", {"Off": 0, "On": 1}),
    "Daytime human detection": ("174", {"Off": 0, "On": 1}),
    "Nighttime human detection": ("173", {"Off": 0, "On": 1}),
    "Human detection precision": ("224", {str(n): n for n in range(1, 6)}),
}


def _setting_choices(saved, name):
    sound_light = saved.get("sound_light") is True
    code, choices = REQUESTS[name]
    if code in BASIC_FLAGS:
        flags = saved.get("basic_features", {})
        mask = flags.get(BASIC_FLAGS[code], 0)
        if code == "202":
            # The app assigns bits to 50 Hz, 60 Hz, Auto, then Off.
            bits = (8, 1, 2, 4)
            return {key: value for key, value in choices.items() if mask & bits[value]}
        return choices if mask else {}
    if code == "325":
        mask = saved.get("alarm_duration_mask", 0) if sound_light else 0
        return {label: value for label, value in choices.items() if mask & (1 << value)}
    if code in ALARM_CODES and not sound_light:
        return {}
    if code == "201" and not (saved.get("alarm_modes") is True):
        return {}
    if code == "178":
        mask = saved.get("alarm_interval_mask", 0)
        return {label: value for label, value in choices.items() if mask & (1 << value)}
    return choices

def account(email, password):
    from cloudedge.client import AppProfile, CloudEdgeClient

    class Client(CloudEdgeClient):
        def _load_session_cache(self):
            return None

        def _save_session_cache(self, session_data):
            pass

    profile = AppProfile(source_app="81", partner_id="81", p2p_brand="81",
                         app_version="5.5.2", app_version_code="552")
    client = Client(email, password, "GB", "+44", app_profile=profile, enable_network_ping=False)
    client.logger = logging.Logger(__name__, level=logging.CRITICAL + 1)
    return client


def _basic_features(version, caps):
    if not isinstance(caps, dict):
        return {}
    features = {}
    for key in BASIC_FLAGS.values():
        raw = caps.get(key)
        if type(raw) is str and raw.isascii() and raw.isdigit() and len(raw) <= 3:
            raw = int(raw)
        if type(raw) is not int or raw <= 0:
            continue
        if key == "flp" and (type(version) is not int or version < 6):
            continue
        features[key] = raw & 15 if key == "flk" else 1
    return features


def _interval_mask(row, caps):
    version = row.get("capability_version")
    afq = caps.get("afq") if isinstance(caps, dict) else None
    if type(version) is not int or version < 22:
        return 0
    if type(afq) is str and afq.isascii() and afq.isdigit() and len(afq) <= 3:
        afq = int(afq)
    return afq if type(afq) is int and 0 < afq <= 127 else 0


def _features(row):
    caps = row.get("capabilities")
    lwm = caps.get("lwm") if isinstance(caps, dict) else None
    sla = caps.get("sla") if isinstance(caps, dict) else None
    version = row.get("capability_version")
    # Limit requests to the app profile with method and built-in tone selection.
    sound_light = (type(version) is int and version >= 77
                   and type(sla) in (int, str) and str(sla) == "7")
    rbl = caps.get("rbl") if sound_light else None
    sdv = caps.get("sdv") if sound_light else None
    # The app indexes the unfiltered duration array by displayed position.
    # Only a contiguous prefix preserves that correspondence.
    durations = int(sdv) if type(sdv) in (int, str) and str(sdv) in ("1", "3", "7", "15") else 0
    return {"basic_features": _basic_features(version, caps),
            "sound_light": sound_light,
            "red_blue_alarm": type(rbl) in (int, str) and str(rbl) == "1",
            "alarm_duration_mask": durations,
            "alarm_interval_mask": _interval_mask(row, caps),
            "alarm_modes": type(lwm) in (int, str) and str(lwm) == "1"}


def _owned_camera(client, device):
    for row in client._get_owned_devices(enhance=False):
        if (str(row.get("serial_number")) == device["snNum"]
                and str(row.get("device_id")) == str(device["deviceID"])
                and row.get("host_key") == device["hostKey"]):
            return row
    raise ValueError


def refresh_features(settings, saved):
    """Read just the matched camera's flags without changing the login or media keys."""
    config = load_profile(settings)
    device = config["device"]
    if (saved["serial"] != device["snNum"] or saved["device"] != str(device["deviceID"])
            or str(saved["session"]["userID"]) != str(config["profile"]["extra_params"]["clientid"])):
        raise ValueError
    client = restore(saved)
    try:
        row = _owned_camera(client, device)
        caps = row.get("capabilities")
        if (not isinstance(caps, dict) or not caps or type(row.get("capability_version")) is not int
                or row["capability_version"] <= 0):
            raise ValueError
        return _features(row)
    finally:
        client._session.close()


def camera_session(client, config, email, row):
    """Snapshot only the selected owner's session and this camera's token."""
    device = config["device"]
    serial = device["snNum"]
    session = client.session_data
    if str(session["userID"]) != str(config["profile"]["extra_params"]["clientid"]):
        raise ValueError
    token = client._device_tokens[client._format_sn(serial)]
    if not token.get("token") or not token.get("t"):
        raise ValueError
    return {**_features(row),
            "email": email.strip(), "session": deepcopy(session),
            "token": {"token": token["token"], "t": token["t"]},
            "serial": serial, "device": str(device["deviceID"])}


def authorize(settings, email, password):
    """Bind the optional session to the exact configured camera and owner."""
    config = load_profile(settings)
    device = config["device"]
    client = account(email.strip(), password)
    try:
        if not client.authenticate():
            raise ValueError
        return camera_session(client, config, email, _owned_camera(client, device))
    finally:
        client._session.close()


def restore(saved):
    client = account(saved["email"], "")
    client.session_data = deepcopy(saved["session"])
    client.BASE_URL = client.session_data["apiServer"]
    client.OPENAPI_BASE_URL = client.session_data["openapiServer"]
    client._device_tokens[client._format_sn(saved["serial"])] = dict(saved["token"])
    return client


def _session_rejected(error):
    from cloudedge.client import AuthenticationError, SESSION_INVALID_RESULT_CODES

    return (isinstance(error, AuthenticationError)
            and str(error.details.get("error_code")) in SESSION_INVALID_RESULT_CODES)


def motion_store(hass, entry_id):
    return Store(hass, 1, f"{DOMAIN}.{entry_id}.vendor_motion", private=True, atomic_writes=True)


def phone_choices(hass, current="off"):
    """Only list individual Companion App actions, never the broadcast service."""
    choices = {"off": "Off"}
    for action in sorted(hass.services.async_services().get("notify", {})):
        if action.startswith("mobile_app_"):
            name = action.removeprefix("mobile_app_")
            choices[action] = f"{name} · Text"
            choices[f"{action}:picture"] = f"{name} · Text and SD picture"
    if current not in choices:
        choices[current] = f"{current} (unavailable)"
    return choices


def push_in_use(entries, session, current=None):
    owner = str(session["session"]["userID"])
    return any(other is not current and other.options.get("motion_push")
               and str(other.data.get("vendor_session", {}).get("session", {}).get("userID")) == owner
               for other in entries)


class Cloud:
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.push = entry.options.get("motion_push", False)
        self.controls = entry.options.get("vendor_controls", False)
        self.saved = entry.data["vendor_session"]
        self.values = {}
        self.observed = None
        self.listeners = set()
        self.events = set()
        self.motion_history = deque(maxlen=500)
        self.phone_tasks = set()
        self._phone_until = None
        self.motion_sequence = 0
        self._history_store = None
        self._history_changed = False
        self._history_pending = False
        self.lock = asyncio.Lock()
        self.client = None
        self.listener = None
        self.cancel_retry = None
        self.closed = False
        self.connected = False
        self.status = "starting"
        self.next_read = 0.0
        self.cancel_pending = None

    @callback
    def video_changed(self):
        if self.entry.runtime_data.state == "live":
            self.activity()

    @callback
    def activity(self):
        """Allow time for a wake report to reach the vendor cache."""
        if (self.closed or self.status == "reconnect_required" or self.client is None
                or self.cancel_pending is not None
                or self.lock.locked() or self.hass.loop.time() < self.next_read):
            return
        self.cancel_pending = async_call_later(self.hass, _REPORT_DELAY, self._due)

    @callback
    def _due(self, now):
        self.cancel_pending = None
        if not self.closed:
            self.entry.async_create_background_task(
                self.hass, self._refresh_after_activity(), "ieGeek status after activity"
            )

    def read_failed(self, error):
        rejected = _session_rejected(error)
        self.status = "reconnect_required" if rejected else "refresh_failed"
        if rejected and not self.closed:
            if self.cancel_pending:
                self.cancel_pending()
                self.cancel_pending = None
            if self.cancel_retry:
                self.cancel_retry()
                self.cancel_retry = None
            if (self.hass.config_entries.async_get_entry(self.entry.entry_id) is self.entry
                    and self.entry.data.get("vendor_session") == self.saved):
                # Only the optional account failed. Keep the camera entry loaded.
                self.entry.async_start_reauth(self.hass)
        self.notify()

    async def _refresh_after_activity(self):
        async with self.lock:
            if self.closed or self.hass.loop.time() < self.next_read:
                return
            try:
                await self.read()
            except Exception as error:
                self.read_failed(error)

    def notify(self):
        for callback in tuple(self.listeners):
            callback()

    async def load_history(self):
        store = motion_store(self.hass, self.entry.entry_id)
        try:
            rows = await store.async_load()
        except (HomeAssistantError, OSError):
            _LOGGER.warning("Could not load motion history. Keeping new reports in memory")
            return
        self._history_store = store
        if not isinstance(rows, list):
            return
        for row in rows[-self.motion_history.maxlen:]:
            if not isinstance(row, list) or len(row) != 3:
                continue
            stamp, kind, seq = row
            if (kind not in ("pir", "motion") or not isinstance(stamp, str)
                    or type(seq) is not int or seq <= self.motion_sequence):
                continue
            try:
                received = datetime.fromisoformat(stamp)
            except ValueError:
                continue
            if received.tzinfo != UTC or received.year == 9999:
                continue
            self.motion_history.append((received, kind, seq))
            self.motion_sequence = seq

    @callback
    def _history_rows(self):
        self._history_pending = False
        return [[stamp.isoformat(), kind, seq] for stamp, kind, seq in self.motion_history]

    def on_motion(self, device, name, code, motion, *_):
        if motion and str(device) == self.saved["device"] and code in (1, 2):
            self.hass.loop.call_soon_threadsafe(self.motion, "pir" if code == 1 else "motion")

    def motion(self, kind):
        if self.closed:
            return
        self.motion_sequence += 1
        self.motion_history.append((datetime.now(UTC), kind, self.motion_sequence))
        if self._history_store and not self._history_pending:
            self._history_changed = True
            self._history_pending = True
            self._history_store.async_delay_save(self._history_rows, 5)
        self.activity()
        for callback in tuple(self.events):
            callback(kind)
        phone = self.entry.options.get("motion_phone", "off")
        if self.push and phone.startswith("mobile_app_"):
            now = monotonic()
            if self._phone_until is None or now >= self._phone_until:
                # Reserve before scheduling so reports in the same loop turn coalesce.
                self._phone_sequence = self.motion_sequence
                self._phone_until = now + self.entry.options.get("phone_cooldown", 0)
                task = self.entry.async_create_background_task(
                    self.hass, self._phone_alert(phone, *self.motion_history[-1]), "ieGeek phone alert"
                )
                self.phone_tasks.add(task)
                task.add_done_callback(self.phone_tasks.discard)
        if self.entry.options.get("motion_alerts"):
            from homeassistant.components import persistent_notification
            persistent_notification.async_create(
                self.hass, "The camera reported motion via ieGeek Cam.",
                title=self.entry.title, notification_id=f"iegeek_motion_{self.entry.entry_id}",
            )

    async def _phone_alert(self, phone, received, kind, sequence):
        from homeassistant.helpers import entity_registry
        from homeassistant.util.dt import as_local

        service, _, mode = phone.partition(":")
        tag = f"iegeek-{self.entry.entry_id}-{sequence}"
        label = "PIR" if kind == "pir" else "Motion"
        message = f"{label} report received at {as_local(received):%H:%M:%S}."

        async def send(**extra):
            await self.hass.services.async_call("notify", service, {
                "title": self.entry.title, "message": message, "data": {"tag": tag, **extra},
            }, blocking=True)

        try:
            await send()
        except Exception:
            if sequence == self._phone_sequence:
                self._phone_until = None
            _LOGGER.warning("Could not send the ieGeek phone alert")
            return
        if mode != "picture":
            return
        await asyncio.sleep(_PICTURE_DELAY)
        if self.closed or not self.hass.services.has_service("notify", service):
            return
        image = entity_registry.async_get(self.hass).async_get_entity_id(
            "image", DOMAIN, f"{self.entry.unique_id}:sd_image")
        if not image or not self.hass.states.get(image):
            return
        try:
            response = await self.hass.services.async_call(
                DOMAIN, "load_motion_image", {"entity_id": image, "sequence": sequence,
                                               "cache_only": False},
                blocking=True, return_response=True,
            )
            result = response.get(image, {})
            state = self.hass.states.get(image)
            if (not self.closed and result.get("loaded") and result.get("sequence") == sequence
                    and state and state.attributes.get("recording_start") == result["recording_start"]):
                await send(image=f"/api/image_proxy/{image}", alert_once=True)
        except Exception:
            _LOGGER.warning("Could not add the SD picture to the ieGeek phone alert")

    def connection(self, connected):
        if not self.closed and self.connected != connected:
            self.connected = connected
            self.notify()

    def start_listener(self):
        from cloudedge.mqtt import CloudEdgeMqttListener

        if not self.client.get_mqtt_config():
            self.client.refresh_mqtt_config()
        listener = CloudEdgeMqttListener(
            self.client, on_motion=self.on_motion,
            on_connect=lambda: self.hass.loop.call_soon_threadsafe(self.connection, True),
            on_disconnect=lambda: self.hass.loop.call_soon_threadsafe(self.connection, False),
        )
        try:
            if not listener.start():
                raise ConnectionError
        except Exception:
            listener.stop()
            raise
        self.listener = listener

    async def ensure_listener(self, attempt=0):
        """Called under the session lock. The running MQTT loop owns reconnects."""
        if (self.closed or not self.push or not self.client or self.listener is not None
                or self.status == "reconnect_required"):
            return
        if self.cancel_retry:
            self.cancel_retry()
            self.cancel_retry = None
        try:
            await self.hass.async_add_executor_job(self.start_listener)
        except Exception as error:
            if self.closed:
                return
            if _session_rejected(error):
                self.read_failed(error)
                return
            if attempt == len(_LISTENER_RETRIES):
                _LOGGER.warning("Motion listener could not start. Refresh vendor status to retry")
                return

            @callback
            def retry(now):
                self.cancel_retry = None
                if not self.closed:
                    self.entry.async_create_background_task(
                        self.hass, self.retry_listener(attempt + 1), "ieGeek motion startup"
                    )

            delay = _LISTENER_RETRIES[attempt]
            self.cancel_retry = async_call_later(self.hass, delay, retry)
            _LOGGER.warning("Motion listener could not start. Retrying in %s seconds", delay)

    async def retry_listener(self, attempt):
        async with self.lock:
            await self.ensure_listener(attempt)

    async def start(self):
        async with self.lock:
            if self.closed:
                return
            try:
                self.entry.runtime_data.listeners.add(self.video_changed)
                self.client = await self.hass.async_add_executor_job(restore, self.saved)
                await self.read()
            except Exception as error:
                self.read_failed(error)
            await self.ensure_listener()

    @property
    def alarm_modes(self):
        return self.controls and self.saved.get("alarm_modes") is True

    @property
    def sound_light(self):
        return self.controls and self.saved.get("sound_light") is True

    @property
    def red_blue_alarm(self):
        return self.sound_light and self.saved.get("red_blue_alarm") is True

    def setting_choices(self, name):
        return _setting_choices(self.saved if self.controls else {}, name)

    def profile_choices(self):
        """List only profile-dependent choices, independent of write permission."""
        return {name: list(options) for name in REQUESTS
                if not _setting_choices({}, name)
                and (options := _setting_choices(self.saved, name))}

    @property
    def status_codes(self):
        codes = list(CODES)
        for name, (code, _) in REQUESTS.items():
            if code not in codes and self.setting_choices(name):
                codes.append(code)
        if self.sound_light:
            codes.append("152")
        return tuple(codes)

    def fetch_status(self):
        """Snapshot only the configured device and its platform credentials."""
        client = self.client
        serial = self.saved["serial"]
        with client._state_lock:
            raw = client.get_device_config(serial, list(self.status_codes))
            token = client._device_tokens.get(client._format_sn(serial))
            session = client.session_data
            if (not token or not token.get("token") or not token.get("t")
                    or session.get("userID") != self.saved["session"]["userID"]
                    or session.get("userToken") != self.saved["session"].get("userToken")):
                return raw, None
            updated = dict(self.saved["session"])
            for key in ("iotPlatformKeys", "iotCredentialsFromPlatform",
                        "iotCredentialsExpireTime", "mqtt"):
                if key in session:
                    updated[key] = deepcopy(session[key])
            return raw, dict(self.saved, session=updated,
                             token={"token": token["token"], "t": token["t"]})

    async def read(self):
        # Bound failed attempts too. A manual read or setting readback
        # supersedes any pending activity refresh.
        self.next_read = self.hass.loop.time() + _ACTIVITY_INTERVAL
        if self.cancel_pending:
            self.cancel_pending()
            self.cancel_pending = None
        raw, refreshed = await self.hass.async_add_executor_job(self.fetch_status)
        values = raw.get("iot")
        if not isinstance(values, dict):
            raise ValueError
        codes = self.status_codes
        parsed = {k: int(v) for k, v in values.items()
                  if k in codes and k not in ("115", "116") and type(v) in (str, int) and str(v).isascii()
                  and str(v).isdigit() and len(str(v)) <= 3}
        if not parsed:
            raise ValueError
        # Never advance the timestamp or lose a known battery reading
        # on a partial response. Some models never report a percentage.
        if ("154" in values or "154" in self.values) and parsed.get("154", 101) > 100:
            raise ValueError
        # A concurrent options flow may already have replaced or disabled the session.
        if (refreshed and refreshed != self.saved and not self.closed
                and self.entry.data.get("vendor_session") == self.saved):
            self.hass.config_entries.async_update_entry(
                self.entry, data=dict(self.entry.data, vendor_session=refreshed)
            )
            self.saved = refreshed
        if parsed.get("114") == 1:
            for code in ("115", "116"):
                capacity = values.get(code)
                if isinstance(capacity, str) and len(capacity) <= 14:
                    parsed[code] = capacity
        if not self.closed and self.entry.data.get("vendor_session") == self.saved:
            for flow in self.entry.async_get_active_flows(self.hass, {SOURCE_REAUTH}):
                if flow_id := flow.get("flow_id"):
                    self.hass.config_entries.flow.async_abort(flow_id)
        self.values = parsed
        self.observed = datetime.now(UTC)
        self.status = "ready"
        self.notify()

    async def refresh(self):
        async with self.lock:
            if self.closed:
                return
            try:
                await self.read()
            except Exception as error:
                self.read_failed(error)
                if self.status == "reconnect_required":
                    raise HomeAssistantError(
                        "The vendor rejected the saved session. Reconnect in Configure."
                    ) from None
                raise HomeAssistantError("Cannot read ieGeek status. Check connectivity and retry. "
                                         "If this continues, reconnect in Configure.") from None
            await self.ensure_listener()

    async def _send_setting(self, params):
        if self.status == "reconnect_required":
            raise HomeAssistantError("Reconnect the vendor account before changing settings")
        if self.closed or not self.controls or self.client is None:
            raise HomeAssistantError("Camera setting requests are unavailable")
        try:
            ok = await self.hass.async_add_executor_job(
                self.client.set_device_config, self.saved["serial"], params, False)
        except Exception as error:
            if _session_rejected(error):
                self.read_failed(error)
            ok = False
        if not ok:
            raise HomeAssistantError("The vendor did not confirm the request.")

    async def request_red_blue_alarm(self, enabled):
        async with self.lock:
            if not self.red_blue_alarm or type(enabled) is not bool:
                raise HomeAssistantError("Red and blue alarm lights are unavailable")
            await self._send_setting({"330": int(enabled)})

    async def request_night_vision(self, mode):
        from .backend.night_vision import MODES

        # Reading 209 can affect camera output. Send only the selected request.
        async with self.lock:
            await self._send_setting({"209": MODES[mode]})

    async def request_area(self, points):
        from .backend.human_area import encode_area

        encoded = encode_area(points)
        async with self.lock:
            # Property 232 has no reliable readback. Never query it here.
            await self._send_setting({"232": encoded})

    async def request(self, name, option):
        async with self.lock:
            choices = self.setting_choices(name)
            if option not in choices:
                raise HomeAssistantError(f"{name} option is unavailable for this camera")
            code = REQUESTS[name][0]
            params = {code: choices[option]}
            if code == "105":
                params["104"] = 0
            await self._send_and_refresh(params)

    async def request_alarm_volume(self, value):
        async with self.lock:
            if not self.sound_light:
                raise HomeAssistantError("Alarm volume is unavailable for this camera")
            if type(value) not in (int, float) or not 0 <= value <= 100 or int(value) != value:
                raise HomeAssistantError("Choose a whole alarm volume from 0 to 100")
            await self._send_and_refresh({"152": int(value)})

    async def _send_and_refresh(self, params):
        await self._send_setting(params)
        try:
            await self.read()
        except Exception as error:
            self.read_failed(error)

    async def close(self):
        self.closed = True
        for task in self.phone_tasks:
            task.cancel()
        if self.phone_tasks:
            await asyncio.gather(*self.phone_tasks, return_exceptions=True)
        # Serialize unload with any delayed write already in the executor.
        if self._history_changed:
            await self._history_store.async_save(self._history_rows())
        if self.cancel_retry:
            self.cancel_retry()
            self.cancel_retry = None
        self.entry.runtime_data.listeners.discard(self.video_changed)
        if self.cancel_pending:
            self.cancel_pending()
            self.cancel_pending = None
        async with self.lock:
            if self.listener:
                await self.hass.async_add_executor_job(self.listener.stop)
            if self.client:
                await self.hass.async_add_executor_job(self.client._session.close)
