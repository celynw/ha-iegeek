"""Read-only camera SD calendar and playback framing."""

import base64
import json
import struct

VVP_MAGIC = 0x56565099
VVP_VERSION = 1
HTTP_REQUEST_COMMAND = 0x8000
HTTP_RESPONSE_COMMAND = 0x8001
HEADER = struct.Struct("!IIII32sI")
HEADER_SIZE = HEADER.size  # 52 bytes


def _credential_bytes(value: str | bytes, label: str) -> bytes:
    raw = value.encode("utf-8") if isinstance(value, str) else bytes(value)
    if b"\0" in raw:
        raise ValueError(f"{label} must not contain a NUL byte")
    return raw


def build_sd_day_http_request(day, host_key: str) -> bytes:
    """Build the request body observed in the app's WebRTC SD timeline."""
    path = "/devices/record/search_by_day"
    payload = json.dumps({
        "action": "POST", "rec_type": 0, "videoid": 0, "version": 1,
        "day": day.strftime("%Y%m%d"), "deviceurl": f"http://127.0.0.1{path}",
    }, separators=(",", ":")).replace("/", r"\/").encode("ascii")
    return _build_device_http_request("POST", path, host_key, payload)


def build_sd_month_http_request(month, host_key: str) -> bytes:
    """Build the monthly SD calendar request observed on WebRTC."""
    path = "/devices/record/search_by_month"
    payload = json.dumps({
        "action": "POST", "rec_type": 0, "videoid": 0,
        "month": month.isoformat()[:7].replace("-", ""), "deviceurl": f"http://127.0.0.1{path}",
    }, separators=(",", ":")).replace("/", r"\/").encode("ascii")
    return _build_device_http_request("POST", path, host_key, payload)


def _build_device_http_request(method: str, path: str, host_key: str, payload: bytes = b"") -> bytes:
    authorization = base64.b64encode(b"admin:" + _credential_bytes(host_key, "host key"))
    headers = [
        f"{method} {path} HTTP/1.0".encode("ascii"),
        b"Host: 127.0.0.1",
        b"User-Agent: Awesome HTTP Client",
        b"Content-Type: text/plain, charset=us-ascii",
        b"Connection: close",
        b"Authorization: Basic " + authorization,
    ]
    if payload:
        headers.append(f"Content-Length: {len(payload)}".encode("ascii"))
    return b"\r\n".join(headers) + b"\r\n\r\n" + payload


def parse_response_frame(frame: bytes, expected_sequence: int) -> bytes:
    """Return the body of one complete 0x8001 response frame.

    This checks framing and sequence only; the response's 32-byte signature is
    retained by the frame but not verified because its signer is not yet traced.
    """
    if len(frame) < HEADER_SIZE:
        raise ValueError("incomplete VVP response header")
    magic, version, sequence, command, _signature, body_length = HEADER.unpack_from(frame)
    if magic != VVP_MAGIC:
        raise ValueError(f"unexpected VVP magic: 0x{magic:08x}")
    if version != VVP_VERSION:
        raise ValueError(f"unexpected VVP version: {version}")
    if command != HTTP_RESPONSE_COMMAND:
        raise ValueError(f"unexpected VVP response command: 0x{command:04x}")
    if sequence != expected_sequence:
        raise ValueError(f"response sequence {sequence} does not match {expected_sequence}")
    if len(frame) != HEADER_SIZE + body_length:
        raise ValueError("VVP response length does not match the frame")
    return frame[HEADER_SIZE:]
