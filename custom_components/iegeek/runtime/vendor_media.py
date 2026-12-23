"""Run the synchronous cloudplus media engine with async vendor signaling."""

import asyncio
from concurrent.futures import Future
from types import SimpleNamespace

from .vendor_lan import direct_session


class _MediaSignaling:
    # The connection owns its reader and heartbeat. The media worker only
    # contributes the offer and tells signaling when it has the answer.
    sock = None

    def __init__(self, connection, loop):
        self.connection = connection
        self.loop = loop
        self.offer = Future()
        self.answer = Future()

    def send_offer(self, _camera, sdp):
        self.offer.set_result(sdp)
        return {"sdp": self.answer.result()}

    def send_candidate_complete(self, _camera):
        pending = asyncio.run_coroutine_threadsafe(
            self.connection.candidate_complete(1, 1), self.loop,
        )
        try:
            pending.result(timeout=2)
        finally:
            pending.cancel()
        return {}

    def send_heartbeat(self, **_kwargs):
        pass


async def _stream_direct(connection, lan, turn_factory, create_streamer, *, timeout):
    signaling = _MediaSignaling(connection, asyncio.get_running_loop())
    streamer = worker = None

    async def make_offer(transport):
        nonlocal streamer, worker
        streamer = create_streamer(signaling, transport)
        worker = asyncio.create_task(asyncio.to_thread(streamer.run_session))
        offer = asyncio.wrap_future(signaling.offer)
        done, _ = await asyncio.wait((offer, worker), return_when=asyncio.FIRST_COMPLETED)
        if worker in done:
            worker.result()
            raise ConnectionError("Media worker exited before sending its offer")
        return offer.result()

    async def finish_worker():
        nonlocal worker
        if worker is None:
            return
        signaling.answer.cancel()
        try:
            if not worker.done():
                await asyncio.to_thread(streamer.request_stop)
        finally:
            await asyncio.gather(worker, return_exceptions=True)
            worker = None

    try:
        async with direct_session(connection, lan, turn_factory, make_offer, timeout=timeout) as answer:
            signaling.answer.set_result(answer)
            try:
                return await asyncio.shield(worker)
            finally:
                await finish_worker()
    finally:
        # A negotiation error can leave the worker waiting for the answer.
        await finish_worker()


async def stream_direct(connection, lan, device, *, on_video, on_audio=None, timeout=60, tunnel_factory=None):
    """Stream a paired camera with the patched cloudplus media dependency.

    The caller opens signaling and the LAN transport. Pass the camera's
    owner-issued media identity and key. Callbacks run in the media worker.
    Cancelling the coroutine stops the stream before releasing its transport.
    """
    from ._cloudplus.p2p_streamer.engine import P2PStreamer
    from ._cloudplus.turn_client import TurnClient

    if device.get("deviceUUID") != connection.camera or not device.get("hostKey"):
        raise ValueError("Expected the paired camera identity and media key")

    class DirectStreamer(P2PStreamer):
        def __init__(self, signaling, transport):
            super().__init__(
                SimpleNamespace(app_profile="iegeek"), device,
                on_video=on_video, on_audio=on_audio, vvp_quality=105,
            )
            self._direct_signaling = signaling
            self._direct_transport = transport
            if tunnel_factory is not None:
                self._tunnel_factory = tunnel_factory

        def _run_session_once(self, host_key, **_kwargs):
            transport = self._direct_transport
            self._active_sock = transport.sock
            try:
                return self._stream_with_turn(
                    self._direct_signaling, transport, self._device_uuid, host_key,
                    {}, "", "", direct_addresses=(transport.bind_ip, transport.camera_ip),
                )
            finally:
                self._send_active_stop()
                self._active_stop_live = None
                self._active_sock = None

    return await _stream_direct(connection, lan, TurnClient, DirectStreamer, timeout=timeout)
