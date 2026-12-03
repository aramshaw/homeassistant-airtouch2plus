"""TCP keepalive must be enabled on every new session (ported from nathanvdh 0.9.x)."""
import asyncio
import socket

import pytest

from airtouch2.common.NetClient import NetClient


@pytest.mark.asyncio
async def test_connect_enables_tcp_keepalive():
    async def server_session(reader, writer):
        try:
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(server_session, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    async def noop():
        pass

    client = NetClient("127.0.0.1", port, noop, noop)
    try:
        assert await client.connect()
        sock = client._writer.get_extra_info("socket")
        assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) != 0
    finally:
        await client.stop()
        server.close()
        await server.wait_closed()


# Issue #6: dead-link detection relies on these options (see #7). Skip a
# platform that lacks the constant.
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, expected",
    [
        ("TCP_KEEPIDLE", 5),
        ("TCP_KEEPINTVL", 1),
        ("TCP_KEEPCNT", 5),
        ("TCP_USER_TIMEOUT", 10000),
    ],
)
async def test_connect_sets_dead_link_detection_options(name, expected):
    if not hasattr(socket, name):
        pytest.skip(f"{name} not available on this platform")

    async def server_session(reader, writer):
        try:
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(server_session, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    async def noop():
        pass

    client = NetClient("127.0.0.1", port, noop, noop)
    try:
        assert await client.connect()
        sock = client._writer.get_extra_info("socket")
        assert sock.getsockopt(socket.IPPROTO_TCP, getattr(socket, name)) == expected
    finally:
        await client.stop()
        server.close()
        await server.wait_closed()
