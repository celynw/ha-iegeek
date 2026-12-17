"""Shared ownership of the camera's single local media session."""

import fcntl
import os
from pathlib import Path


def acquire_capture_lock(private: Path) -> int:
    """Return a locked descriptor. Its owner must close it after the session."""
    descriptor = os.open(private / "snapshot_capture.lock",
                         os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor
