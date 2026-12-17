"""Local preferences sent on camera settings requests."""

from ._control import unix_request

HUMAN_FIELDS = {
    "human_detection": "108",
    "human_day": "174",
    "human_night": "173",
    "human_precision": "224",
}
KEYS = {"pir_sensitivity": "151", "sd_duration": "105", "general_motion": "106", **HUMAN_FIELDS}
OPTIONS = {
    "general_motion": {"disabled": 0, "enabled": 1},
    "pir_sensitivity": {str(n): n for n in range(1, 11)},
    "sd_duration": {"ten_seconds": 5, "twenty_seconds": 3},
    "human_detection": {"disabled": 0, "enabled": 1},
    "human_day": {"disabled": 0, "enabled": 1},
    "human_night": {"disabled": 0, "enabled": 1},
    "human_precision": {str(n): n for n in range(1, 6)},
}


def preferences(profile):
    if not profile:
        return None
    return {
        name: next((option for option, code in choices.items()
                    if profile.get(KEYS[name]) == code), None)
        for name, choices in OPTIONS.items()
    }


def deliver(directory, expected):
    reply = unix_request(directory / "camera_local_control.sock",
                         {"deliver_startup_preferences": True}, 65)
    if not isinstance(reply, dict) or reply.get("ok") is not True or reply.get("synced") != expected:
        raise ConnectionError("Camera did not echo the requested preferences")
