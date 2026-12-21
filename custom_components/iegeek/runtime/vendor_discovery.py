"""Single regional MsgSvr lookup. Run in an executor, never during import."""
import ipaddress
import json
import socket
import time

from . import msgsvr_codec as wire


def request(sdk, timestamp):
    payload = dict(action="conf", ver=sdk, t=timestamp)
    return wire.build_frame(wire.NODE_CLIENT, wire.METHOD_DIRECT, wire.CMD_STATUS,
                            json.dumps(payload, separators=(",", ":")))


def endpoint(packet):
    reply = wire.parse_frame(packet)
    body = reply["json"]
    if (reply["node"] != 0xA3 or reply["cmd"] != wire.CMD_STATUS
            or reply["method"] != wire.METHOD_ROUTED or not isinstance(body, dict)
            or body.get("action") != "conf"):
        raise ValueError("Unexpected discovery response")
    route = body.get("contact")
    if not isinstance(route, dict) or route.get("transport") != "tcp":
        raise ValueError("Missing TCP contact")
    address = ipaddress.IPv4Address(route.get("ip", ""))
    port = route.get("port")
    if (not address.is_global or address.is_multicast
            or type(port) is not int or not 1 <= port <= 65535):
        raise ValueError("Invalid public signaling endpoint")
    return str(address), port


def discover(region, sdk, *, timeout=3):
    if region not in ("eu", "us", "as", "cn"):
        raise ValueError("Unsupported signaling region")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.connect((f"{region}ce.mearicloud.com", 9253))
        sock.send(request(sdk, f"{time.time():.3f}"))
        return endpoint(sock.recv(4096))
