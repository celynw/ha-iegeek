"""Bounded push-to-talk handoff from WebRTC to the live media worker."""

from collections import deque
import struct
from threading import Lock
from time import monotonic


def voice_frame(index, payload):
    """Pack one 40 ms, 8 kHz mono mu-law frame for the direct KCP channel."""
    from Crypto.Cipher import DES3
    from ._cloudplus.p2p_streamer.codec import STREAM_ENCRYPT_KEY

    if len(payload) != 320:
        raise ValueError("Expected 320 audio samples")
    header = struct.pack("<13I", 0xFA010000, 364 << 16, index, 0, 0, 130, 250, 0, 16, 1, 0, 0, 320)
    data = header + payload
    cipher = DES3.new(STREAM_ENCRYPT_KEY[:24].ljust(24, b"\0"), DES3.MODE_ECB)
    return data[:40] + cipher.encrypt(data[40:368]) + data[368:]


class Talk:
    """One speaker per camera. Only the media worker writes KCP packets."""

    def __init__(self):
        self.lock = Lock()
        self.owner = None
        self.frames = deque(maxlen=4)
        self.open_sn = None
        self.sequence = 21
        self.ready = False

    def start(self, owner):
        with self.lock:
            if self.owner is not None or self.open_sn is not None:
                return False
            self.owner = owner
            self.started = self.last_input = monotonic()
            return True

    def stop(self, owner):
        with self.lock:
            if self.owner is owner:
                self._clear()

    def _clear(self):
        self.owner = None
        self.ready = False
        self.frames.clear()

    def reset(self):
        with self.lock:
            self._clear()
            self.open_sn = None
            self.sequence = 21

    def feed(self, owner, data):
        with self.lock:
            if self.owner is owner and self.ready and len(data) == 320:
                self.last_input = monotonic()
                self.frames.append(data)

    def pump(self, tunnel, command, ending=False):
        with self.lock:
            now = monotonic()
            if self.owner is not None and (
                ending or now - self.started >= 30 or now - self.last_input >= 2
            ):
                self._clear()
            if self.owner is None:
                if self.open_sn is not None:
                    self.open_sn = None
                    command(0x1351, self.sequence)
                    self.sequence += 1
                return
            if self.open_sn is None:
                self.open_sn = tunnel.sn_send
                self.index = 0
                self.next_send = now + 0.43
                command(0x1350, self.sequence)
                self.sequence += 1
            elif now >= self.next_send and self.open_sn in tunnel.acked_sns:
                self.ready = True
                if self.frames:
                    tunnel.send_data(voice_frame(self.index, self.frames.popleft()))
                    self.index += 1
                    self.next_send = max(now, self.next_send + 0.04)
