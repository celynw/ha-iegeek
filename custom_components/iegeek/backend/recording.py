"""Local NAS preferences shared by Home Assistant and the capture process."""

from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile


@dataclass(frozen=True)
class RecordingPreferences:
    seconds: int = 10
    audio: bool = True
    enabled: bool = True


def read_preferences(directory):
    def read(name, default, choices):
        try:
            value = (directory / name).read_text(encoding="ascii").strip()
        except FileNotFoundError:
            return default
        if value not in choices:
            raise ValueError(f"Invalid setting in {name}")
        return value

    return RecordingPreferences(
        int(read("nas_clip_seconds", "10", ("0", "10", "20"))),
        read("nas_clip_audio", "on", ("on", "off")) == "on",
        read("nas_capture", "on", ("on", "off")) == "on",
    )


def _save(directory, name, value):
    stream = NamedTemporaryFile(dir=directory, mode="w", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(value + "\n")
        temporary.replace(directory / name)
    finally:
        temporary.unlink(missing_ok=True)


def save_seconds(directory, seconds):
    if type(seconds) is not int or seconds not in (0, 10, 20):
        raise ValueError("Unsupported NAS recording length")
    _save(directory, "nas_clip_seconds", str(seconds))


def save_capture(directory, enabled):
    if type(enabled) is not bool:
        raise ValueError("Invalid NAS capture preference")
    _save(directory, "nas_capture", "on" if enabled else "off")


def save_audio(directory, enabled):
    if type(enabled) is not bool:
        raise ValueError("Invalid NAS audio preference")
    _save(directory, "nas_clip_audio", "on" if enabled else "off")
