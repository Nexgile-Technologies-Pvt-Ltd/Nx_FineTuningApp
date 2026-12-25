"""The shared HTTP client: `httpx`, with the check between it and the network.

`httpx` follows a redirect by sending a new request to its transport, so the check sees
each step. The socket is opened by `_PinnedBackend`, to an address that was checked.
"""

from __future__ import annotations

import ssl
import threading
from collections.abc import AsyncIterator, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any

import anyio.to_thread
import httpcore
import httpx

from nx_engine.contracts.security import EgressPurpose, EgressState
from nx_engine.modules.security.egress import guard, network

if TYPE_CHECKING:
    from nx_engine.modules.security.egress.service import EgressService, Route

OURS = frozenset({"transport", "mounts", "proxy", "proxies", "verify", "cert", "trust_env"})


def client(egress: EgressService, purpose: EgressPurpose, options: dict[str, Any]) -> httpx.Client:
    http2 = _prepare(options)
    transport = CheckedTransport(egress, purpose, http2=http2)
    return httpx.Client(transport=transport, trust_env=False, **options)


def async_client(
    egress: EgressService, purpose: EgressPurpose, options: dict[str, Any]
) -> httpx.AsyncClient:
    http2 = _prepare(options)
    transport = AsyncCheckedTransport(egress, purpose, http2=http2)
    return httpx.AsyncClient(transport=transport, trust_env=False, **options)


def _prepare(options: dict[str, Any]) -> bool:
    ours = OURS & options.keys()
    if ours:
        raise TypeError(f"The security module sets this itself: {', '.join(sorted(ours))}")
    return bool(options.pop("http2", False))


type _Key = tuple[str | None, network.FileVersion]
"""The proxy, and the certificates of the company."""


class _Pins:
    """The addresses that were checked last, for each name and port."""

    def __init__(self) -> None:
        self._found: dict[tuple[str, int], tuple[str, ...]] = {}
        self._lock = threading.Lock()

    def add(self, host: str, port: int, addresses: Iterable[str]) -> None:
        with self._lock:
            self._found[host, port] = tuple(addresses)

    def get(self, host: str, port: int) -> tuple[str, ...]:
        with self._lock:
            found = self._found.get((host, port))
        if not found:
            raise httpcore.ConnectError("This address was not checked.")
        return found


class _PinnedBackend(httpcore.NetworkBackend):
    def __init__(self, pins: _Pins) -> None:
        self._pins = pins
        self._real = httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        failure: Exception | None = None
        for address in self._pins.get(host.strip("[]"), port):
            try:
                with guard.allowed(addresses=[address]):
                    return self._real.connect_tcp(
                        address, port, timeout, local_address, socket_options
                    )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as error:
                failure = error
        raise failure or httpcore.ConnectError("No address answered.")

    def connect_unix_socket(self, *_: Any, **__: Any) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("The app does not use this kind of connection.")


class _AsyncPinnedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, pins: _Pins) -> None:
        self._pins = pins
        self._real = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        failure: Exception | None = None
        for address in self._pins.get(host.strip("[]"), port):
            try:
                with guard.allowed(addresses=[address]):
                    return await self._real.connect_tcp(
                        address, port, timeout, local_address, socket_options
                    )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as error:
                failure = error
        raise failure or httpcore.ConnectError("No address answered.")

    async def connect_unix_socket(self, *_: Any, **__: Any) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("The app does not use this kind of connection.")

    async def sleep(self, seconds: float) -> None:
        await self._real.sleep(seconds)


def _pool_options(
    proxy: network.Proxy | None, certificates: ssl.SSLContext, http2: bool
) -> dict[str, Any]:
    options: dict[str, Any] = {
        "ssl_context": certificates,
        "max_connections": 100,
        "max_keepalive_connections": 20,
        "keepalive_expiry": 5.0,
        "http2": http2,
    }
    if proxy is not None:
        settings = httpx.Proxy(url=proxy.url)
        options["proxy_url"] = httpcore.URL(
            scheme=settings.url.raw_scheme,
            host=settings.url.raw_host,
            port=settings.url.port,
            target=b"/",
        )
        options["proxy_auth"] = settings.raw_auth
        if settings.url.scheme == "https":
            options["proxy_ssl_context"] = certificates
    return options


class CheckedTransport(httpx.BaseTransport):
    def __init__(self, egress: EgressService, purpose: EgressPurpose, *, http2: bool) -> None:
        self._egress = egress
        self._purpose = purpose
        self._http2 = http2
        self._pins = _Pins()
        self._transports: dict[_Key, httpx.HTTPTransport] = {}
        self._lock = threading.Lock()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        route = self._egress.route(str(request.url), self._purpose)
        transport = self._transport_for(route)
        note = self._egress.start(route)
        count = _Count(self._egress, note)
        assert isinstance(request.stream, httpx.SyncByteStream)
        request = httpx.Request(
            request.method,
            request.url,
            headers=request.headers,
            stream=_Sent(request.stream, count),
            extensions=request.extensions,
        )
        try:
            response = transport.handle_request(request)
        except BaseException:
            count.end(EgressState.FAILED)
            raise
        assert isinstance(response.stream, httpx.SyncByteStream)
        response.stream = _Received(response.stream, count)
        return response

    def _transport_for(self, route: Route) -> httpx.HTTPTransport:
        _pin(self._pins, self._egress, route)
        file = self._egress.certificate_file
        key = (route.proxy.url if route.proxy else None, network.version_of(file))
        with self._lock:
            if key not in self._transports:
                options = _pool_options(
                    route.proxy,
                    network.trusted_certificates(file),
                    self._http2,
                )
                options["network_backend"] = _PinnedBackend(self._pins)
                self._transports[key] = _transport(options)
            return self._transports[key]

    def close(self) -> None:
        for transport in self._transports.values():
            transport.close()


class AsyncCheckedTransport(httpx.AsyncBaseTransport):
    def __init__(self, egress: EgressService, purpose: EgressPurpose, *, http2: bool) -> None:
        self._egress = egress
        self._purpose = purpose
        self._http2 = http2
        self._pins = _Pins()
        self._transports: dict[_Key, httpx.AsyncHTTPTransport] = {}
        self._lock = threading.Lock()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        # The check reads the database and looks up a name, so it runs beside the loop.
        transport, note = await anyio.to_thread.run_sync(self._check, str(request.url))
        count = _Count(self._egress, note)
        assert isinstance(request.stream, httpx.AsyncByteStream)
        request = httpx.Request(
            request.method,
            request.url,
            headers=request.headers,
            stream=_AsyncSent(request.stream, count),
            extensions=request.extensions,
        )
        try:
            response = await transport.handle_async_request(request)
        except BaseException:
            count.end(EgressState.FAILED)
            raise
        assert isinstance(response.stream, httpx.AsyncByteStream)
        response.stream = _AsyncReceived(response.stream, count)
        return response

    def _check(self, url: str) -> tuple[httpx.AsyncHTTPTransport, str | None]:
        route = self._egress.route(url, self._purpose)
        transport = self._transport_for(route)
        return transport, self._egress.start(route)

    def _transport_for(self, route: Route) -> httpx.AsyncHTTPTransport:
        _pin(self._pins, self._egress, route)
        file = self._egress.certificate_file
        key = (route.proxy.url if route.proxy else None, network.version_of(file))
        with self._lock:
            if key not in self._transports:
                options = _pool_options(
                    route.proxy,
                    network.trusted_certificates(file),
                    self._http2,
                )
                options["network_backend"] = _AsyncPinnedBackend(self._pins)
                self._transports[key] = _async_transport(options)
            return self._transports[key]

    async def aclose(self) -> None:
        for transport in self._transports.values():
            await transport.aclose()


def _pin(pins: _Pins, egress: EgressService, route: Route) -> None:
    if route.proxy is None:
        pins.add(route.permit.host, route.permit.port, route.permit.addresses)
    else:
        found = egress.look_up_proxy(route.proxy)
        pins.add(route.proxy.host, route.proxy.port, found)


# `httpx` has no public way to give its transport another network backend. These two set
# the pool that the transport uses. The version is fixed in the lockfile, a test checks
# that the backend is really used, and if it ever were not, the guard would refuse the
# connection.


def _transport(options: Mapping[str, Any]) -> httpx.HTTPTransport:
    transport = httpx.HTTPTransport(trust_env=False)
    transport._pool.close()
    kind = httpcore.HTTPProxy if "proxy_url" in options else httpcore.ConnectionPool
    transport._pool = kind(**options)
    return transport


def _async_transport(options: Mapping[str, Any]) -> httpx.AsyncHTTPTransport:
    transport = httpx.AsyncHTTPTransport(trust_env=False)
    kind = httpcore.AsyncHTTPProxy if "proxy_url" in options else httpcore.AsyncConnectionPool
    transport._pool = kind(**options)
    return transport


# -- counting what goes through --------------------------------------------------- #


class _Count:
    """Counts the content, without headers and encryption."""

    def __init__(self, egress: EgressService, note: str | None) -> None:
        self._egress = egress
        self._note = note
        self._ended = False
        self.sent = 0
        self.received = 0

    def end(self, state: EgressState) -> None:
        if not self._ended:
            self._ended = True
            self._egress.end(self._note, state, self.sent, self.received)


class _Sent(httpx.SyncByteStream):
    def __init__(self, stream: httpx.SyncByteStream, count: _Count) -> None:
        self._stream, self._count = stream, count

    def __iter__(self) -> Iterator[bytes]:
        for part in self._stream:
            self._count.sent += len(part)
            yield part

    def close(self) -> None:
        self._stream.close()


class _Received(httpx.SyncByteStream):
    def __init__(self, stream: httpx.SyncByteStream, count: _Count) -> None:
        self._stream, self._count = stream, count
        self._state = EgressState.DONE

    def __iter__(self) -> Iterator[bytes]:
        try:
            for part in self._stream:
                self._count.received += len(part)
                yield part
        except Exception:
            self._state = EgressState.FAILED
            raise

    def close(self) -> None:
        try:
            self._stream.close()
        finally:
            self._count.end(self._state)


class _AsyncSent(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream, count: _Count) -> None:
        self._stream, self._count = stream, count

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for part in self._stream:
            self._count.sent += len(part)
            yield part

    async def aclose(self) -> None:
        await self._stream.aclose()


class _AsyncReceived(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream, count: _Count) -> None:
        self._stream, self._count = stream, count
        self._state = EgressState.DONE

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for part in self._stream:
                self._count.received += len(part)
                yield part
        except Exception:
            self._state = EgressState.FAILED
            raise

    async def aclose(self) -> None:
        try:
            await self._stream.aclose()
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(self._count.end, self._state)
