"""Authenticated iroh QUIC transport for private PGA loopback services.

Only explicitly paired endpoint keys can open a PGA HTTP or mesh sync stream.
Pairing uses an isolated ALPN with one bounded JSON request and response. Raw
PGA HTTP bytes stay inside the authenticated QUIC stream and loopback sockets.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

EXEC_ALPN = b"pga/mesh/workspace/2"
HTTP_ALPN = b"pga/mesh/http/1"
SYNC_ALPN = b"pga/mesh/sync/1"
PAIR_ALPN = b"pga/mesh/pair/1"
PAIR_MAX_BYTES = 4096
COPY_CHUNK_BYTES = 64 * 1024
AUTHORIZATION_POLL_SECONDS = 0.25
log = logging.getLogger(__name__)

Authorize = Callable[[str, str], bool | Awaitable[bool]]
PairHandler = Callable[[str, dict[str, Any]], dict[str, Any] | Awaitable[dict[str, Any]]]


@dataclass(eq=False)
class _PeerSession:
    peer_id: str
    scope: str
    connection: Any
    task: asyncio.Task | None = None


def _library():
    try:
        import iroh
    except ImportError as exc:
        raise RuntimeError("PGA iroh transport requires the Python 'iroh' package") from exc
    return iroh


def _endpoint_id(endpoint_id: Any) -> str:
    value = endpoint_id.to_bytes().hex()
    if len(value) != 64:
        raise ValueError("invalid iroh endpoint identity")
    return value


def ticket_id(ticket: str) -> str:
    """Return the authenticated identity embedded in a portable endpoint ticket."""
    iroh = _library()
    try:
        parsed = iroh.EndpointTicket.from_string(ticket)
        return _endpoint_id(parsed.endpoint_addr().id())
    except Exception as exc:
        raise ValueError("invalid iroh endpoint ticket") from exc


def _decode_frame(data: bytes, limit: int) -> dict[str, Any]:
    if len(data) < 4:
        raise ValueError("truncated iroh request frame")
    size = struct.unpack("!I", data[:4])[0]
    if not 1 <= size <= limit or len(data) != size + 4:
        raise ValueError("invalid iroh request frame size")
    try:
        value = json.loads(data[4:])
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid iroh request JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("iroh request must be a JSON object")
    return value


def _encode_frame(value: dict[str, Any], limit: int) -> bytes:
    try:
        payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid iroh response JSON") from exc
    if not 1 <= len(payload) <= limit:
        raise ValueError("iroh response exceeds size limit")
    return struct.pack("!I", len(payload)) + payload


class IrohTransport:
    """Serve and dial pinned iroh endpoints, exposing authorized local TCP gateways.

    `authorize` must read the current persisted peer list on every call. Scope
    `http` exposes the remote PGA loopback web service. Scope `sync` exposes the
    same loopback listener to a paired PGA mesh client, which still authenticates
    each `/v1/mesh/*` call using the existing shared mesh token.
    """

    def __init__(
        self,
        *,
        secret_key: bytes,
        local_port: int | None,
        sync_port: int | None = None,
        authorize: Authorize,
        pair_handler: PairHandler | None = None,
        relay_urls: list[str] | None = None,
        bind_addr: str | None = None,
        connect_timeout: float = 20,
    ):
        if not isinstance(secret_key, bytes) or not secret_key:
            raise ValueError("iroh secret key must be bytes")
        sync_port = local_port if sync_port is None else sync_port
        if local_port is not None and (not isinstance(local_port, int) or not 1 <= local_port <= 65535):
            raise ValueError("PGA HTTP loopback port must be between 1 and 65535")
        if sync_port is not None and (not isinstance(sync_port, int) or not 1 <= sync_port <= 65535):
            raise ValueError("PGA sync loopback port must be between 1 and 65535")
        if bind_addr is not None and (not isinstance(bind_addr, str) or not bind_addr):
            raise ValueError("invalid iroh bind address")
        if relay_urls is not None and any(not isinstance(url, str) or not url.startswith("https://")
                                          for url in relay_urls):
            raise ValueError("iroh relay URLs must use HTTPS")
        self.secret_key = secret_key
        self.local_port = local_port
        self.sync_port = sync_port
        self.authorize = authorize
        self.workspace_handler = None
        self.pair_handler = pair_handler
        self.relay_urls = relay_urls
        self.bind_addr = bind_addr
        self.connect_timeout = connect_timeout
        self.endpoint = None
        self._accept_task: asyncio.Task | None = None
        self._connections: set[asyncio.Task] = set()
        self._sessions: dict[tuple[str, str], set[_PeerSession]] = {}
        self._session_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._session_events: dict[tuple[str, str], asyncio.Event] = {}
        self._dialing: dict[tuple[str, str], asyncio.Task] = {}
        self._gateways: dict[tuple[str, str, int], asyncio.AbstractServer] = {}
        self._gateway_endpoints = {}
        self._closed = False

    @property
    def endpoint_id(self) -> str:
        if self.endpoint is None:
            raise RuntimeError("iroh transport is not started")
        return _endpoint_id(self.endpoint.id())

    def ticket(self) -> str:
        if self.endpoint is None:
            raise RuntimeError("iroh transport is not started")
        iroh = _library()
        return str(iroh.EndpointTicket.from_addr(self.endpoint.addr()))

    async def ticket_for(self, peer_id: str) -> str | None:
        """Return a refreshed address hint for a known peer after a connection."""
        if self.endpoint is None:
            raise RuntimeError("iroh transport is not started")
        if len(peer_id) != 64 or any(char not in "0123456789abcdef" for char in peer_id):
            raise ValueError("invalid iroh endpoint identity")
        iroh = _library()
        addr = await self.endpoint.remote_addr(iroh.EndpointId.from_bytes(bytes.fromhex(peer_id)))
        return str(iroh.EndpointTicket.from_addr(addr)) if addr is not None else None

    async def start(self):
        if self.endpoint is not None:
            return self
        self._closed = False
        iroh = _library()
        if self.relay_urls is None:
            preset = iroh.preset_n0()
            relay_mode = None
        else:
            preset = iroh.preset_minimal()
            relay_mode = (iroh.RelayMode.custom_from_urls(self.relay_urls) if self.relay_urls
                          else iroh.RelayMode.disabled())
        options: dict[str, Any] = {
            "preset": preset,
            "secret_key": self.secret_key,
            "alpns": [HTTP_ALPN, SYNC_ALPN, PAIR_ALPN] + ([EXEC_ALPN] if self.workspace_handler else []),
        }
        if self.bind_addr is not None:
            options["bind_addr"] = self.bind_addr
        if relay_mode is not None:
            options["relay_mode"] = relay_mode
        iroh.iroh_ffi.uniffi_set_event_loop(asyncio.get_running_loop())
        self.endpoint = await iroh.Endpoint.bind(iroh.EndpointOptions(**options))
        self._accept_task = asyncio.create_task(self._accept_loop(), name="pga-iroh-accept")
        return self

    async def close(self):
        self._closed = True
        for session in (s for sessions in self._sessions.values() for s in sessions):
            try:
                session.connection.close(0, b"transport shutdown")
            except Exception:
                pass
        for server in self._gateways.values():
            server.close()
        await asyncio.gather(*(server.wait_closed() for server in self._gateways.values()),
                             return_exceptions=True)
        self._gateways.clear()
        self._gateway_endpoints.clear()
        if self._accept_task:
            self._accept_task.cancel()
            await asyncio.gather(self._accept_task, return_exceptions=True)
            self._accept_task = None
        for task in tuple(self._connections):
            task.cancel()
        if self._connections:
            await asyncio.gather(*tuple(self._connections), return_exceptions=True)
        self._sessions.clear()
        self._session_locks.clear()
        self._session_events.clear()
        self._dialing.clear()
        if self.endpoint is not None:
            await self.endpoint.close()
            self.endpoint = None

    async def _allowed(self, peer_id: str, scope: str) -> bool:
        try:
            # Opening a bidirectional execution transport grants no shell access.
            # The receiving end verifies its separate grant on every new stream.
            result = self.authorize(peer_id, "sync" if scope == "exec-session" else scope)
            if inspect.isawaitable(result):
                result = await result
            return result is True
        except Exception:
            log.info("iroh peer authorization failed")
            return False

    def _track(self, coroutine, name: str):
        task = asyncio.create_task(coroutine, name=name)
        self._connections.add(task)
        task.add_done_callback(self._connection_done)
        return task

    def _connection_done(self, task: asyncio.Task):
        self._connections.discard(task)
        if task.cancelled():
            return
        try:
            error = task.exception()
        except asyncio.CancelledError:
            return
        if error:
            log.debug("iroh connection task ended")

    async def _accept_loop(self):
        while not self._closed:
            try:
                incoming = await self.endpoint.accept_next()
                if incoming is None:
                    return
                self._track(self._handle_incoming(incoming), "pga-iroh-incoming")
            except asyncio.CancelledError:
                raise
            except Exception:
                if not self._closed:
                    log.warning("iroh accept failed", exc_info=True)
                    await asyncio.sleep(0.2)

    async def _handle_incoming(self, incoming):
        try:
            accepting = await incoming.accept()
            connection = await accepting.connect()
            peer_id = _endpoint_id(connection.remote_id())
            alpn = connection.alpn()
            if alpn == EXEC_ALPN:
                if self.workspace_handler and await self._allowed(peer_id, "exec-session"):
                    await self._register_session(connection, peer_id, "exec-session")
                else:
                    connection.close(1, b"workspace not authorized")
                return
            if alpn == PAIR_ALPN:
                if self.pair_handler is not None:
                    await self._serve_pair(connection, peer_id)
                else:
                    connection.close(1, b"pairing unavailable")
                return
            scope = "http" if alpn == HTTP_ALPN else "sync" if alpn == SYNC_ALPN else None
            if scope is None or not await self._allowed(peer_id, scope):
                connection.close(1, b"not authorized")
                return
            local_port = self.local_port if scope == "http" else self.sync_port
            if local_port is None:
                connection.close(1, b"no local PGA service")
                return
            await self._register_session(connection, peer_id, scope)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("iroh connection closed", exc_info=True)

    async def _serve_pair(self, connection, peer_id: str):
        stream = await connection.accept_bi()
        recv, send = stream.recv(), stream.send()
        try:
            request = _decode_frame(await asyncio.wait_for(
                recv.read_to_end(PAIR_MAX_BYTES + 4), self.connect_timeout), PAIR_MAX_BYTES,
            )
            if not self.pair_handler:
                raise ValueError("pairing unavailable")
            if request.get("claimant_endpoint_id") != peer_id:
                raise ValueError("pairing identity does not match the authenticated connection")
            result = self.pair_handler(peer_id, request)
            if inspect.isawaitable(result):
                result = await result
            if not isinstance(result, dict):
                raise ValueError("pair handler returned an invalid result")
            if "ok" in result:
                raise ValueError("pair handler response uses a reserved field")
            response = {"ok": True, **result}
        except Exception:
            log.info("iroh pairing request rejected")
            response = {"ok": False, "error": "pairing rejected"}
        try:
            try:
                frame = _encode_frame(response, PAIR_MAX_BYTES)
            except ValueError:
                frame = _encode_frame({"ok": False, "error": "pairing rejected"}, PAIR_MAX_BYTES)
            await send.write_all(frame)
            await send.finish()
        finally:
            # Let the requester receive the final response before tearing down QUIC.
            # Closing immediately after finish races recv.read_to_end() on the other
            # endpoint in the Python FFI and can surface a spurious IrohError.
            try:
                await asyncio.wait_for(send.stopped(), timeout=2)
            except (asyncio.TimeoutError, Exception):
                pass
            connection.close(0, b"pairing complete")

    def _session_key(self, peer_id: str, scope: str):
        return peer_id, scope

    def _session_lock(self, key):
        return self._session_locks.setdefault(key, asyncio.Lock())

    @staticmethod
    def _usable_session(session: _PeerSession) -> bool:
        return bool(session.task and not session.task.done()
                    and session.connection.close_reason() is None)

    def _usable_sessions(self, key):
        sessions = self._sessions.get(key, set())
        dead = {session for session in sessions if not self._usable_session(session)}
        sessions.difference_update(dead)
        if not sessions:
            self._sessions.pop(key, None)
        return tuple(sessions)

    async def _register_session(self, connection, peer_id: str, scope: str) -> _PeerSession:
        """Pool accepted and dialed connections alike so either endpoint can open streams."""
        key = self._session_key(peer_id, scope)
        async with self._session_lock(key):
            return self._register_session_locked(connection, peer_id, scope, key)

    def _register_session_locked(self, connection, peer_id: str, scope: str, key) -> _PeerSession:
        for current in self._usable_sessions(key):
            if current.connection.stable_id() == connection.stable_id():
                return current
        session = _PeerSession(peer_id=peer_id, scope=scope, connection=connection)
        self._sessions.setdefault(key, set()).add(session)
        self._session_events.setdefault(key, asyncio.Event()).set()
        session.task = self._track(self._serve_session(session), "pga-iroh-session")
        return session

    async def _session_for(self, endpoint, peer_id: str, scope: str):
        """Reuse a peer session; share one dial while allowing incoming dials to win."""
        if self.endpoint is None or self._closed:
            raise RuntimeError("iroh transport is not running")
        if not await self._allowed(peer_id, scope):
            raise PermissionError("iroh peer is not authorized for this service")
        key = self._session_key(peer_id, scope)
        async with self._session_lock(key):
            if sessions := self._usable_sessions(key):
                return sessions[0].connection
            event = self._session_events.setdefault(key, asyncio.Event())
            event.clear()
            dial = self._dialing.get(key)
            if dial is None or dial.done():
                dial = self._track(self._dial_session(endpoint, peer_id, scope, key), "pga-iroh-dial")
                self._dialing[key] = dial
            arrived = asyncio.create_task(event.wait())
        try:
            done, _ = await asyncio.wait({dial, arrived}, return_when=asyncio.FIRST_COMPLETED)
            if arrived in done:
                async with self._session_lock(key):
                    if sessions := self._usable_sessions(key):
                        if not dial.done() and self._dialing.get(key) is dial:
                            dial.cancel()
                        return sessions[0].connection
            return (await dial).connection
        finally:
            if not arrived.done():
                arrived.cancel()
            await asyncio.gather(arrived, return_exceptions=True)

    async def _dial_session(self, endpoint, peer_id: str, scope: str, key):
        connection = None
        try:
            alpn = {"http": HTTP_ALPN, "sync": SYNC_ALPN, "exec-session": EXEC_ALPN}[scope]
            connection = await asyncio.wait_for(
                self.endpoint.connect(endpoint, alpn), self.connect_timeout,
            )
            if _endpoint_id(connection.remote_id()) != peer_id:
                connection.close(1, b"endpoint identity mismatch")
                raise PermissionError("iroh endpoint identity does not match the trusted peer")
            if not await self._allowed(peer_id, scope):
                connection.close(1, b"peer authorization revoked")
                raise PermissionError("iroh peer authorization was revoked")
            return await self._register_session(connection, peer_id, scope)
        except asyncio.CancelledError:
            if connection is not None:
                registered = any(s.connection.stable_id() == connection.stable_id()
                                 for s in self._sessions.get(key, set()))
                if not registered:
                    connection.close(0, b"incoming peer session preferred")
            raise
        finally:
            async with self._session_lock(key):
                if self._dialing.get(key) is asyncio.current_task():
                    self._dialing.pop(key, None)

    async def _serve_session(self, session: _PeerSession):
        key = self._session_key(session.peer_id, session.scope)
        connection = session.connection
        accept_task = None
        stream_tasks: set[asyncio.Task] = set()
        monitor = asyncio.create_task(
            self._monitor_authorization(session.peer_id, session.scope),
        )
        try:
            while not self._closed:
                accept_task = asyncio.create_task(connection.accept_bi())
                done, _ = await asyncio.wait(
                    {accept_task, monitor}, return_when=asyncio.FIRST_COMPLETED,
                )
                if monitor in done:
                    if monitor.result():
                        connection.close(1, b"peer authorization revoked")
                        return
                    monitor = asyncio.create_task(
                        self._monitor_authorization(session.peer_id, session.scope),
                    )
                if accept_task in done:
                    try:
                        stream = accept_task.result()
                    except Exception:
                        return
                    if session.scope == "exec-session":
                        if not self.workspace_handler or not await self._allowed(session.peer_id, "workspace"):
                            await self._reset_stream(stream)
                            continue
                        task = self._track(self.workspace_handler(stream, session.peer_id), "pga-iroh-workspace")
                    else:
                        local_port = self.local_port if session.scope == "http" else self.sync_port
                        if local_port is None or not await self._allowed(session.peer_id, session.scope):
                            await self._reset_stream(stream)
                            continue
                        task = self._track(self._serve_tcp_stream(stream, session.peer_id, session.scope, local_port),
                                           "pga-iroh-tcp")
                    stream_tasks.add(task)
                    task.add_done_callback(stream_tasks.discard)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("iroh peer session ended")
        finally:
            monitor.cancel()
            if accept_task and not accept_task.done():
                accept_task.cancel()
            await asyncio.gather(*(t for t in (monitor, accept_task) if t), return_exceptions=True)
            sessions = self._sessions.get(key)
            if sessions:
                sessions.discard(session)
                if not sessions:
                    self._sessions.pop(key, None)
            if stream_tasks:
                for task in tuple(stream_tasks):
                    task.cancel()
                await asyncio.gather(*tuple(stream_tasks), return_exceptions=True)
            if connection.close_reason() is None:
                try:
                    connection.close(0, b"peer session ended")
                except Exception:
                    pass

    async def send_pair(self, ticket: str, request: dict[str, Any]) -> dict[str, Any]:
        """Send a bounded enrollment request over the isolated pairing ALPN."""
        endpoint, expected_id = self._ticket_endpoint(ticket)
        if self.endpoint is None:
            raise RuntimeError("iroh transport is not started")
        connection = await asyncio.wait_for(self.endpoint.connect(endpoint, PAIR_ALPN), self.connect_timeout)
        try:
            actual_id = _endpoint_id(connection.remote_id())
            if actual_id != expected_id:
                raise ValueError("iroh invitation endpoint identity changed")
            if request.get("claimant_endpoint_id") != self.endpoint_id:
                raise ValueError("pairing request must identify this authenticated endpoint")
            return await asyncio.wait_for(
                self._exchange_pair(connection, request), self.connect_timeout,
            )
        finally:
            connection.close(0, b"pairing request complete")

    async def _exchange_pair(self, connection, request):
        stream = await connection.open_bi()
        recv, send = stream.recv(), stream.send()
        await send.write_all(_encode_frame(request, PAIR_MAX_BYTES))
        await send.finish()
        response = _decode_frame(await recv.read_to_end(PAIR_MAX_BYTES + 4), PAIR_MAX_BYTES)
        if response.get("ok") is not True:
            raise ValueError("iroh invitation was rejected")
        return {key: value for key, value in response.items() if key != "ok"}

    def _ticket_endpoint(self, ticket: str):
        iroh = _library()
        try:
            parsed = iroh.EndpointTicket.from_string(ticket)
            addr = parsed.endpoint_addr()
            return addr, _endpoint_id(addr.id())
        except Exception as exc:
            raise ValueError("invalid iroh endpoint ticket") from exc

    async def gateway(self, ticket: str, *, scope: str = "http", port: int = 0) -> str:
        """Open a loopback-only TCP gateway to a paired node's PGA HTTP listener."""
        if scope not in {"http", "sync"}:
            raise ValueError("iroh gateway scope must be 'http' or 'sync'")
        endpoint, peer_id = self._ticket_endpoint(ticket)
        if self.endpoint is None:
            raise RuntimeError("iroh transport is not started")
        if not await self._allowed(peer_id, scope):
            raise PermissionError("iroh peer is not authorized for this PGA gateway")
        if port and not 1 <= port <= 65535:
            raise ValueError("invalid loopback gateway port")
        key = (peer_id, scope, port)
        self._gateway_endpoints[key] = endpoint
        existing = self._gateways.get(key)
        if existing:
            actual_port = existing.sockets[0].getsockname()[1]
            return f"http://127.0.0.1:{actual_port}"
        server = await asyncio.start_server(
            lambda reader, writer: self._track(
                self._gateway_client(reader, writer, self._gateway_endpoints.get(key, endpoint), peer_id, scope), "pga-iroh-gateway",
            ),
            host="127.0.0.1", port=port, limit=COPY_CHUNK_BYTES,
        )
        self._gateways[key] = server
        actual_port = server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{actual_port}"

    def refresh_gateway_address(self, ticket: str):
        """Keep open page URLs valid when the paired endpoint advertises new routes."""
        endpoint, peer_id = self._ticket_endpoint(ticket)
        for key in self._gateway_endpoints:
            if key[0] == peer_id:
                self._gateway_endpoints[key] = endpoint

    async def close_gateway(self, ticket: str, *, scope: str | None = None):
        """Stop a loopback gateway when its pin is removed or its scope is revoked."""
        _, peer_id = self._ticket_endpoint(ticket)
        if scope is not None and scope not in {"http", "sync"}:
            raise ValueError("iroh gateway scope must be 'http' or 'sync'")
        keys = [key for key in self._gateways if key[0] == peer_id and (scope is None or key[1] == scope)]
        servers = [self._gateways.pop(key) for key in keys]
        for key in keys:
            self._gateway_endpoints.pop(key, None)
        for server in servers:
            server.close()
        await asyncio.gather(*(server.wait_closed() for server in servers), return_exceptions=True)

    async def _gateway_client(self, reader, writer, endpoint, peer_id: str, scope: str):
        try:
            if not await self._allowed(peer_id, scope):
                raise PermissionError("peer authorization was revoked")
            connection = await self._session_for(endpoint, peer_id, scope)
            stream = await connection.open_bi()
            await self._pipe_tcp_quic(reader, writer, stream, peer_id, scope)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Keep exception strings out of HTTP errors/logs because they may contain ticket material.
            log.debug("iroh TCP gateway connection ended")
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def _serve_tcp_stream(self, stream, peer_id: str, scope: str, local_port: int):
        if not await self._allowed(peer_id, scope):
            await self._reset_stream(stream)
            return
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", local_port), self.connect_timeout,
            )
        except (OSError, asyncio.TimeoutError):
            await self._reset_stream(stream)
            return
        try:
            await self._pipe_quic_tcp(stream, reader, writer, peer_id, scope)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("iroh TCP forwarding stream ended")
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def _pipe_tcp_quic(self, reader, writer, stream, peer_id: str, scope: str):
        recv, send = stream.recv(), stream.send()
        peer_to_client = asyncio.create_task(self._iroh_to_tcp(recv, writer))
        client_to_peer = asyncio.create_task(self._tcp_to_iroh(reader, send))
        await self._join_copies(peer_to_client, client_to_peer, peer_id, scope, stream, writer)

    async def _pipe_quic_tcp(self, stream, reader, writer, peer_id: str, scope: str):
        recv, send = stream.recv(), stream.send()
        local_to_peer = asyncio.create_task(self._tcp_to_iroh(reader, send))
        peer_to_local = asyncio.create_task(self._iroh_to_tcp(recv, writer))
        await self._join_copies(peer_to_local, local_to_peer, peer_id, scope, stream, writer)

    async def _join_copies(self, first, second, peer_id, scope, stream, writer):
        incoming, outgoing = first, second
        monitor = asyncio.create_task(self._monitor_authorization(peer_id, scope))
        try:
            outgoing_pending = True
            incoming_pending = True
            while incoming_pending or outgoing_pending:
                watched = {monitor}
                if incoming_pending:
                    watched.add(incoming)
                if outgoing_pending:
                    watched.add(outgoing)
                done, _ = await asyncio.wait(watched, return_when=asyncio.FIRST_COMPLETED)
                if monitor in done:
                    if monitor.result():
                        await self._reset_stream(stream)
                        writer.close()
                        await self._cancel_copies(incoming, outgoing)
                        return
                    monitor = asyncio.create_task(self._monitor_authorization(peer_id, scope))
                if incoming in done:
                    incoming_pending = False
                    writer.close()
                    if outgoing_pending:
                        await self._cancel_copies(outgoing)
                        outgoing_pending = False
                if outgoing in done:
                    outgoing_pending = False
                    error = outgoing.exception() if not outgoing.cancelled() else None
                    if error is not None:
                        await self._reset_stream(stream)
                        writer.close()
                        if incoming_pending:
                            await self._cancel_copies(incoming)
                            incoming_pending = False
                        if not isinstance(error, (ConnectionError, OSError, asyncio.CancelledError)):
                            raise error
        except asyncio.CancelledError:
            await self._cancel_copies(incoming, outgoing)
            raise
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)

    @staticmethod
    async def _reset_stream(stream):
        await asyncio.gather(stream.send().reset(1), stream.recv().stop(1), return_exceptions=True)

    @staticmethod
    async def _cancel_copies(*tasks):
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _monitor_authorization(self, peer_id: str, scope: str) -> bool:
        if not await self._allowed(peer_id, scope):
            return True
        while True:
            await asyncio.sleep(AUTHORIZATION_POLL_SECONDS)
            if not await self._allowed(peer_id, scope):
                return True

    @staticmethod
    async def _tcp_to_iroh(reader, send):
        try:
            while chunk := await reader.read(COPY_CHUNK_BYTES):
                await send.write_all(chunk)
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        finally:
            try:
                await send.finish()
            except Exception:
                pass

    @staticmethod
    async def _iroh_to_tcp(recv, writer):
        try:
            while chunk := await recv.read(COPY_CHUNK_BYTES):
                writer.write(chunk)
                await writer.drain()
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        if writer.can_write_eof():
            try:
                writer.write_eof()
                await writer.drain()
            except (ConnectionError, OSError):
                pass
