import socket

import httpx
import pytest


def test_external_storage_and_model_connections_are_blocked_before_connect():
    with socket.socket() as sock:
        for address in (("192.0.2.1", 443), ("media.example.invalid", 443)):
            with pytest.raises(AssertionError, match="External network disabled"):
                sock.connect(address)
            with pytest.raises(AssertionError, match="External network disabled"):
                sock.connect_ex(address)
    with socket.socket(type=socket.SOCK_DGRAM) as udp:
        with pytest.raises(AssertionError, match="External network disabled"):
            udp.sendto(b"fixture", ("192.0.2.1", 1000))


def test_loopback_and_http_mocks_remain_available():
    with socket.socket() as server, socket.socket() as client:
        server.bind(("127.0.0.1", 0))
        server.listen()
        client.connect(("localhost", server.getsockname()[1]))
        with server.accept()[0] as peer:
            client.sendall(b"x")
            assert peer.recv(1) == b"x"

    transport = httpx.MockTransport(lambda _: httpx.Response(200, text="fixture"))
    with httpx.Client(transport=transport) as client:
        assert client.get("https://models.example.invalid").text == "fixture"


@pytest.mark.asyncio
async def test_local_proxy_cannot_forward_external_model_requests():
    with httpx.Client(proxy="http://127.0.0.1:1") as client:
        with pytest.raises(AssertionError, match="External HTTP disabled"):
            client.get("https://models.example.invalid")
    async with httpx.AsyncClient(proxy="http://127.0.0.1:1") as client:
        with pytest.raises(AssertionError, match="External HTTP disabled"):
            await client.get("https://models.example.invalid")
