"""Send a single acknowledged setting while owning a bounded live session."""

import asyncio

from ._control import unix_request
from .live import open_live_capture


async def request_setting(directory, command, payload, value):
    socket = directory / "camera_local_control.sock"
    # The MPEG-TS producer owns the shared capture lock. A busy producer
    # exits without output. Never write on someone else's live session.
    async with open_live_capture((*command, "--local-turn", "--mpegts-stdout",
                                  "--duration", "150")) as stream:
        async with asyncio.timeout(100):
            await stream.readexactly(188)
        task = asyncio.create_task(_send(socket, payload, value))
        try:
            # Keep draining the pipe while waiting for the active channel.
            async with asyncio.timeout(40):
                while not task.done():
                    if not await stream.read(65536):
                        raise ConnectionError("Local stream ended")
                await task
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _send(socket, payload, value):
    await asyncio.sleep(5)
    reply = await asyncio.to_thread(unix_request, socket, {"get_camera_property": 114}, 10)
    properties = reply.get("properties") if isinstance(reply, dict) else None
    if not isinstance(properties, dict) or properties.get("114") != 1:
        raise ConnectionError("Active camera baseline unavailable")
    reply = await asyncio.to_thread(unix_request, socket, payload, 12)
    if not (isinstance(reply, dict) and reply.get("ok") is True
            and reply.get("camera_acknowledged") is True and type(reply.get("requested")) is type(value)
            and reply["requested"] == value):
        raise ConnectionError("Camera request unconfirmed")
    # Let the write settle without a potentially disruptive GET.
    await asyncio.sleep(7)
