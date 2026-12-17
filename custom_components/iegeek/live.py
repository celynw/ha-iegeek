"""Loopback MPEG-TS source for Home Assistant's stream worker."""

import asyncio
import secrets

from aiohttp import web

from .backend.live import open_live_capture


class LiveSource:
    def __init__(self, command: tuple[str, ...], coordinator):
        self._coordinator = coordinator
        self._command = command
        self._path = f"/live/{secrets.token_urlsafe(24)}"
        self._runner = None
        self._url = None
        self._lock = asyncio.Lock()
        self._request = None
        self._closed = False

    async def source(self) -> str | None:
        """Start the listener lazily without waking the camera."""
        async with self._lock:
            if self._closed:
                return None
            if self._runner is None:
                app = web.Application()
                app.router.add_get(self._path, self._handle, allow_head=False)
                runner = web.AppRunner(app, handler_cancellation=True, shutdown_timeout=1,
                                       access_log=None)
                await runner.setup()
                try:
                    await web.TCPSite(runner, "127.0.0.1", 0).start()
                except BaseException:
                    await runner.cleanup()
                    raise
                self._runner = runner
                self._url = f"http://127.0.0.1:{runner.addresses[0][1]}{self._path}"
            return self._url

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            if self._request is not None:
                if not self._request.cancelling():
                    self._request.cancel()
                await asyncio.gather(self._request, return_exceptions=True)
            if self._runner is not None:
                await self._runner.cleanup()
                self._runner = None
                self._url = None

    async def _handle(self, request):
        if self._request is not None or self._closed:
            raise web.HTTPServiceUnavailable()
        self._request = asyncio.current_task()
        try:
            async with open_live_capture(self._command) as media:
                async with asyncio.timeout(25):
                    chunk = await media.read(65536)
                if not chunk:
                    raise web.HTTPServiceUnavailable()
                response = web.StreamResponse(headers={
                    "Content-Type": "video/mp2t",
                    "Cache-Control": "no-store",
                })
                await response.prepare(request)
                self._coordinator.live_session = object()
                try:
                    while chunk:
                        await response.write(chunk)
                        chunk = await media.read(65536)
                    return response
                finally:
                    self._coordinator.live_session = None
        except (TimeoutError, FileNotFoundError, PermissionError) as exc:
            raise web.HTTPServiceUnavailable() from exc
        finally:
            self._request = None
