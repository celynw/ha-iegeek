"""Run the explicit vendor check in the backend environment, outside Core."""

import json
from pathlib import Path
import subprocess


def check_offer(command, installed):
    python, probe = command
    script = Path(probe).with_name("check_firmware.py")
    try:
        result = subprocess.run(
            [python, str(script)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=50, check=True,
        )
        data = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError("Vendor check failed") from None
    if (not isinstance(data, dict) or not installed or data.get("installed") != installed
            or type(data.get("offered")) is not bool):
        raise RuntimeError("Vendor check did not match the installed firmware")
    return data["offered"]
