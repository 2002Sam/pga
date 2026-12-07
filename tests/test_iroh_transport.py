"""Local-only end-to-end checks for the native iroh byte-stream transport."""
import asyncio
import os

import pytest

iroh = pytest.importorskip("iroh")

from pga.mesh.iroh_transport import IrohTransport, ticket_id


def test_local_authenticated_http_gateway_and_pairing():
    async def scenario():
        authorize_a = {}
        authorize_b = {}
        seen = []
        sync_seen = []
        response = b"HTTP/1.1 200 OK\r\nContent-Length: 8\r\nConnection: keep-alive\r\n\r\npga test"
        sync_response = b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nsync"

        async def application(reader, writer, *, sync=False):
            request = await reader.read(16 * 1024)
            (sync_seen if sync else seen).append(request)
            writer.write(sync_response if sync else response)
            await writer.drain()
            if not sync and await reader.read(16 * 1024):
                seen.append(b"second request")
            writer.close()
            await writer.wait_closed()

        async def http_application(reader, writer):
            await application(reader, writer)

        async def sync_application(reader, writer):
            await application(reader, writer, sync=True)

        local_http = await asyncio.start_server(http_application, "127.0.0.1", 0)
        local_port = local_http.sockets[0].getsockname()[1]
        local_sync = await asyncio.start_server(sync_application, "127.0.0.1", 0)
        sync_port = local_sync.sockets[0].getsockname()[1]

        async def pair_handler(remote_id, request):
            assert request["claimant_endpoint_id"] == remote_id
            authorize_a.setdefault(remote_id, set()).update({"http", "sync"})
            return {"role": "sync", "node_id": request["claimant_node_id"]}

        a = IrohTransport(secret_key=os.urandom(32), local_port=local_port,
                          sync_port=sync_port,
                          authorize=lambda peer, scope: scope in authorize_a.get(peer, set()),
                          pair_handler=pair_handler, relay_urls=[], bind_addr="127.0.0.1:0")
        b = IrohTransport(secret_key=os.urandom(32), local_port=local_port,
                          authorize=lambda peer, scope: scope in authorize_b.get(peer, set()),
                          relay_urls=[], bind_addr="127.0.0.1:0")
        try:
            await a.start()
            await b.start()
            assert len(a.endpoint_id) == len(b.endpoint_id) == 64
            a_ticket = a.ticket()
            assert ticket_id(a_ticket) == a.endpoint_id
            authorize_b[a.endpoint_id] = {"http", "sync"}
            paired = await b.send_pair(a_ticket, {
                "invite": "test-invitation",
                "claimant_endpoint_id": b.endpoint_id,
                "claimant_node_id": "node-b",
                "claimant_node_name": "B",
            })
            assert paired == {"role": "sync", "node_id": "node-b"}
            gateway = await b.gateway(a_ticket, scope="http")
            assert gateway.startswith("http://127.0.0.1:")
            host, _, port = gateway.rpartition(":")
            reader, writer = await asyncio.open_connection(host.removeprefix("http://"), int(port))
            request = b"GET /healthz HTTP/1.1\r\nHost: localhost\r\nConnection: keep-alive\r\n\r\n"
            writer.write(request)
            await writer.drain()
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            body = await asyncio.wait_for(reader.readexactly(8), 5)
            assert header + body == response
            assert seen == [request]

            # The dedicated sync ALPN reaches the independently configured port.
            sync_gateway = await b.gateway(a_ticket, scope="sync")
            sync_reader, sync_writer = await asyncio.open_connection(
                "127.0.0.1", int(sync_gateway.rsplit(":", 1)[1]),
            )
            sync_writer.write(b"GET /mesh HTTP/1.1\r\nHost: localhost\r\n\r\n")
            await sync_writer.drain()
            sync_reply = await asyncio.wait_for(sync_reader.read(), 5)
            assert sync_reply.endswith(b"sync")
            sync_writer.close()
            await sync_writer.wait_closed()
            assert len(sync_seen) == 1
            assert await b.ticket_for(a.endpoint_id) is not None

            # Revocation closes an established keep-alive tunnel.
            authorize_a.clear()
            await asyncio.sleep(0.6)
            writer.write(b"GET /blocked HTTP/1.1\r\nHost: localhost\r\n\r\n")
            await writer.drain()
            assert await asyncio.wait_for(reader.read(), 5) == b""
            writer.close()
            await writer.wait_closed()
            assert len(seen) == 1
            await b.close_gateway(a_ticket, scope="http")
            original_id = b.endpoint_id
            await b.close()
            await b.close()
            await b.start()
            assert b.endpoint_id == original_id
        finally:
            await asyncio.gather(a.close(), b.close())
            local_http.close()
            local_sync.close()
            await local_http.wait_closed()
            await local_sync.wait_closed()

    asyncio.run(scenario())


def test_pairing_frames_are_bounded_and_require_json_objects():
    from pga.mesh.iroh_transport import PAIR_MAX_BYTES, _decode_frame, _encode_frame

    frame = _encode_frame({"ok": True}, PAIR_MAX_BYTES)
    assert _decode_frame(frame, PAIR_MAX_BYTES) == {"ok": True}
    with pytest.raises(ValueError, match="size"):
        _decode_frame(b"\xff\xff\xff\xff", PAIR_MAX_BYTES)
    with pytest.raises(ValueError, match="JSON object"):
        _decode_frame(b"\x00\x00\x00\x02[]", PAIR_MAX_BYTES)
    with pytest.raises(ValueError, match="size limit"):
        _encode_frame({"payload": "x" * (PAIR_MAX_BYTES + 1)}, PAIR_MAX_BYTES)


def test_existing_peer_session_supports_reverse_stream_without_reachable_ticket():
    """If B dials A, A can reply over that connection even when B's ticket is unroutable."""
    async def scenario():
        seen_a = []
        seen_b = []

        async def serve(reader, writer, body, seen):
            request = await reader.read(16 * 1024)
            seen.append(request)
            response = (b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode()
                        + b"\r\nConnection: close\r\n\r\n" + body)
            writer.write(response)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async def app_a(reader, writer):
            await serve(reader, writer, b"service-a", seen_a)

        async def app_b(reader, writer):
            await serve(reader, writer, b"service-b", seen_b)

        service_a = await asyncio.start_server(app_a, "127.0.0.1", 0)
        service_b = await asyncio.start_server(app_b, "127.0.0.1", 0)
        auth_a = {}
        auth_b = {}
        a = IrohTransport(
            secret_key=os.urandom(32), local_port=service_a.sockets[0].getsockname()[1],
            authorize=lambda peer, scope: scope in auth_a.get(peer, set()),
            relay_urls=[], bind_addr="127.0.0.1:0", connect_timeout=3,
        )
        b = IrohTransport(
            secret_key=os.urandom(32), local_port=service_b.sockets[0].getsockname()[1],
            authorize=lambda peer, scope: scope in auth_b.get(peer, set()),
            relay_urls=[], bind_addr="127.0.0.1:0", connect_timeout=3,
        )

        async def request(url, path):
            reader, writer = await asyncio.open_connection("127.0.0.1", int(url.rsplit(":", 1)[1]))
            writer.write(f"GET {path} HTTP/1.1\r\nHost: fixture\r\nConnection: close\r\n\r\n".encode())
            await writer.drain()
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 4)
            size = int(next(line.split(b":", 1)[1] for line in header.split(b"\r\n")
                            if line.lower().startswith(b"content-length:")))
            body = await asyncio.wait_for(reader.readexactly(size), 4)
            writer.close()
            await writer.wait_closed()
            return body

        try:
            await a.start()
            await b.start()
            auth_a[b.endpoint_id] = {"http"}
            auth_b[a.endpoint_id] = {"http"}

            # B opens the only routable connection to A.
            stale = iroh.EndpointAddr(id=a.endpoint.id(), relay_url=None, addresses=[])
            old_gateway = await b.gateway(str(iroh.EndpointTicket.from_addr(stale)), scope="http")
            gateway_a = await b.gateway(a.ticket(), scope="http")
            assert old_gateway == gateway_a
            assert await request(gateway_a, "/first") == b"service-a"
            assert len(a._sessions) == len(b._sessions) == 1

            # Keep B's cryptographic identity but strip every network route from
            # its ticket. Success proves A reuses the accepted QUIC connection.
            addr = iroh.EndpointAddr(
                id=iroh.EndpointId.from_bytes(bytes.fromhex(b.endpoint_id)),
                relay_url=None, addresses=[],
            )
            unreachable_b_ticket = str(iroh.EndpointTicket.from_addr(addr))
            assert ticket_id(unreachable_b_ticket) == b.endpoint_id
            gateway_b = await a.gateway(unreachable_b_ticket, scope="http")
            assert await request(gateway_b, "/reverse") == b"service-b"
            assert len(seen_a) == len(seen_b) == 1
            assert len(a._sessions) == len(b._sessions) == 1
        finally:
            await asyncio.gather(a.close(), b.close())
            service_a.close()
            service_b.close()
            await asyncio.gather(service_a.wait_closed(), service_b.wait_closed())

    asyncio.run(scenario())


def test_simultaneous_gateway_pulls_keep_incoming_session_when_reverse_dial_stalls():
    """A pending blackholed dial must yield to a usable incoming peer session."""
    async def scenario():
        seen_a = []
        seen_b = []

        async def make_service(body, seen):
            async def serve(reader, writer):
                request = await reader.read(16 * 1024)
                seen.append(request)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode()
                             + b"\r\nConnection: close\r\n\r\n" + body)
                await writer.drain()
                writer.close()
                await writer.wait_closed()
            return await asyncio.start_server(serve, "127.0.0.1", 0)

        service_a = await make_service(b"a-response", seen_a)
        service_b = await make_service(b"b-response", seen_b)
        auth_a = {}
        auth_b = {}
        a = IrohTransport(secret_key=os.urandom(32), local_port=service_a.sockets[0].getsockname()[1],
                          authorize=lambda peer, scope: scope in auth_a.get(peer, set()),
                          relay_urls=[], bind_addr="127.0.0.1:0", connect_timeout=3)
        b = IrohTransport(secret_key=os.urandom(32), local_port=service_b.sockets[0].getsockname()[1],
                          authorize=lambda peer, scope: scope in auth_b.get(peer, set()),
                          relay_urls=[], bind_addr="127.0.0.1:0", connect_timeout=3)
        dial_started = asyncio.Event()
        dial_cancelled = asyncio.Event()

        async def request(url, path):
            reader, writer = await asyncio.open_connection("127.0.0.1", int(url.rsplit(":", 1)[1]))
            writer.write(f"GET {path} HTTP/1.1\r\nHost: fixture\r\nConnection: close\r\n\r\n".encode())
            await writer.drain()
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            size = int(next(line.split(b":", 1)[1] for line in header.split(b"\r\n")
                            if line.lower().startswith(b"content-length:")))
            body = await asyncio.wait_for(reader.readexactly(size), 5)
            writer.close()
            await writer.wait_closed()
            return body

        try:
            await a.start()
            await b.start()
            auth_a[b.endpoint_id] = {"http"}
            auth_b[a.endpoint_id] = {"http"}
            a_gateway = await a.gateway(b.ticket(), scope="http")
            b_gateway = await b.gateway(a.ticket(), scope="http")

            async def blackholed_connect(*args, **kwargs):
                dial_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    dial_cancelled.set()
                    raise

            a.endpoint.connect = blackholed_connect
            reverse_pull = asyncio.create_task(request(a_gateway, "/reverse-pull"))
            await asyncio.wait_for(dial_started.wait(), 2)
            forward_pull = asyncio.create_task(request(b_gateway, "/forward-pull"))
            assert await asyncio.wait_for(forward_pull, 5) == b"a-response"
            assert await asyncio.wait_for(reverse_pull, 5) == b"b-response"
            assert dial_cancelled.is_set()
            assert len(seen_a) == len(seen_b) == 1
            assert len(a._sessions) == len(b._sessions) == 1
            assert sum(map(len, a._sessions.values())) == sum(map(len, b._sessions.values())) == 1
        finally:
            await asyncio.gather(a.close(), b.close())
            service_a.close()
            service_b.close()
            await asyncio.gather(service_a.wait_closed(), service_b.wait_closed())
        assert not a._sessions and not b._sessions
        assert not a._connections and not b._connections

    asyncio.run(scenario())
