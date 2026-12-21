"""Standard mode negotiation for a camera on the same LAN as the client.

Keep the TURN allocation alive during the media session. Only the direct
transport gets the duplicated UDP socket. No client relay permission or
channel binding is needed for this path.
"""
import asyncio
from contextlib import asynccontextmanager
from ipaddress import IPv4Address


def _allocate(factory, option):
    address = IPv4Address(option["coturn_ip"])
    port = option["coturn_port"]
    if not address.is_global or address.is_multicast or port != 9100:
        raise ValueError("Unexpected TURN endpoint")
    client = factory(str(address), port, option["username"], option["pwd"])
    try:
        client.connect()
        if not client.allocate():
            raise ConnectionError("TURN allocation failed")
        if not client.mapped_ip:
            client.stun_binding()
        if not all((client.mapped_ip, client.mapped_port, client.relay_ip,
                    client.relay_port, client.local_port)):
            raise ConnectionError("Incomplete TURN allocation")
        return client
    except BaseException:
        client.close()
        raise


@asynccontextmanager
async def direct_session(connection, lan, turn_factory, make_offer, *, timeout=60):
    """Negotiate once using an open LAN transport with a bound wake socket.

    Takes ownership of lan. The caller owns connection and the media engine.
    make_offer(lan) returns local SDP asynchronously. Stop the engine before
    leaving this context. The engine must restrict peers to the paired camera.
    """
    allocation = None

    async def prepare(option):
        nonlocal allocation
        task = asyncio.create_task(asyncio.to_thread(_allocate, turn_factory, option))
        try:
            allocation = await asyncio.shield(task)
        except asyncio.CancelledError:
            # A cancelled thread await does not stop the blocking allocation.
            # Collect its result before closing, including on offer timeout.
            result, = await asyncio.gather(task, return_exceptions=True)
            if not isinstance(result, BaseException):
                allocation = result
            raise
        lan.sock.close()
        lan.sock = allocation.sock.dup()
        lan.local_port = allocation.local_port
        lan.mapped_ip, lan.mapped_port = allocation.mapped_ip, allocation.mapped_port
        lan.relay_ip, lan.relay_port = allocation.relay_ip, allocation.relay_port
        return await make_offer(lan)

    try:
        local = {"ip": [lan.bind_ip], "port": lan.wake_sock.getsockname()[1]}
        answer = await connection.negotiate(local, prepare, timeout=timeout)
        yield answer
    finally:
        try:
            lan.close()
        finally:
            if allocation is not None:
                await asyncio.to_thread(allocation.close)
