"""Load only the paired camera identity needed for direct live video."""

from ipaddress import IPv4Address
import json
from pathlib import Path


class InvalidAddress(ValueError):
    """Identify the form field without including its value."""


def load_profile(settings):
    from .runtime._cloudplus.identity import format_sn
    from .runtime.vendor_transport import registration

    addresses = validate_addresses(settings)
    if "identity" in settings:
        data = settings["identity"]
    else:
        path = Path(settings["profile_path"])
        if not path.is_absolute() or not path.is_file():
            raise FileNotFoundError
        if path.stat().st_size > 1048576:
            raise ValueError
        data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError
    for name in ("serial_number", "host_key", "device_id", "owner_user_id"):
        value = data.get(name)
        if type(value) not in (str, int) or not str(value).strip():
            raise ValueError
    sn = str(data["serial_number"])
    uuid = format_sn(sn)
    if len(uuid) != 16 or not isinstance(data["host_key"], str):
        raise ValueError
    return dict(
        device=dict(snNum=sn, deviceUUID=uuid, deviceID=data["device_id"],
                    hostKey=data["host_key"], _category="snap", deviceP2P="webrtc"),
        profile=registration(data["owner_user_id"], brand="81", version="6.3.0a17",
                             country="GB", sdk=15265),
        bind_ip=str(addresses[0]), camera_ip=str(addresses[1]),
    )


def resolve():
    from .runtime.vendor_discovery import discover

    return discover("eu", 15265)


def _address(settings, field):
    try:
        addr = IPv4Address(settings[field])
    except ValueError:
        raise InvalidAddress(field, "invalid_ip") from None
    if (not addr.is_private or addr.is_loopback or addr.is_unspecified
            or addr.is_multicast or addr.is_reserved):
        raise InvalidAddress(field, "invalid_ip")
    return addr


async def with_lan_address(hass, form):
    """Choose the local interface for this camera unless explicitly overridden."""
    from homeassistant.components import network
    from homeassistant.exceptions import HomeAssistantError

    camera = _address(form, "camera_ip")
    bind = form.get("bind_ip", "").strip()
    if not bind:
        try:
            bind = await network.async_get_source_ip(hass, target_ip=str(camera))
        except (HomeAssistantError, OSError):
            raise InvalidAddress("bind_ip", "invalid_ip") from None
    settings = dict(form, bind_ip=bind)
    validate_addresses(settings)
    return settings


def validate_addresses(settings):
    addresses = [_address(settings, field) for field in ("bind_ip", "camera_ip")]
    if addresses[0] == addresses[1]:
        raise InvalidAddress("camera_ip", "same_ip")
    return addresses
