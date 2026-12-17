"""Request a night mode during a private, bounded local media session."""

from .active_setting import request_setting

MODES = {"intelligent_vision": 0, "full_color": 1, "black_and_white": 2}


async def request_mode(directory, command, mode):
    value = MODES[mode]
    await request_setting(directory, command, {"full_color_mode_ack_only": value}, value)
