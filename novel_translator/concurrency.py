"""Application-wide request concurrency limiting across task worker processes.

Each book runs in its own worker process, so a thread-local semaphore cannot
enforce one shared limit.  The Godot backend therefore runs a tiny loopback
coordinator; API clients acquire one permit over a TCP connection and release
it by closing that connection.  A dead worker therefore cannot leak permits.
CLI/single-process use falls back to an in-process limiter with the same API.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import socket
import threading
from contextlib import contextmanager
from typing import Any, Iterator

LIMITER_HOST_ENV = "NOVEL_TRANSLATOR_CONCURRENCY_HOST"
LIMITER_PORT_ENV = "NOVEL_TRANSLATOR_CONCURRENCY_PORT"
LIMITER_TOKEN_ENV = "NOVEL_TRANSLATOR_CONCURRENCY_TOKEN"


class ConcurrencyLimitError(RuntimeError):
    """The shared request-concurrency coordinator is unavailable or refused."""


class LocalConcurrencyLimiter:
    """Thread-safe limiter used by CLI runs and standalone callers."""

    def __init__(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self._active = 0
        self._condition = threading.Condition()

    def set_limit(self, limit: int) -> None:
        with self._condition:
            self._limit = max(1, int(limit))
            self._condition.notify_all()

    @contextmanager
    def acquire(self, stop_event: threading.Event | None = None) -> Iterator[None]:
        from .errors import PipelineCancelled

        with self._condition:
            while self._active >= self._limit:
                if stop_event is not None and stop_event.is_set():
                    raise PipelineCancelled("任务已停止")
                self._condition.wait(timeout=0.1)
            self._active += 1
        try:
            yield
        finally:
            with self._condition:
                self._active = max(0, self._active - 1)
                self._condition.notify()


class RemoteConcurrencyLimiter:
    """Client for :class:`ConcurrencyCoordinator`; one socket is one permit."""

    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        *,
        connect_timeout: float = 5.0,
    ) -> None:
        self.host = str(host)
        self.port = int(port)
        self._token = str(token)
        self.connect_timeout = float(connect_timeout)

    @contextmanager
    def acquire(self, stop_event: threading.Event | None = None) -> Iterator[None]:
        from .errors import PipelineCancelled

        sock: socket.socket | None = None
        try:
            try:
                sock = socket.create_connection(
                    (self.host, self.port), timeout=self.connect_timeout
                )
            except OSError as exc:
                raise ConcurrencyLimitError(
                    f"无法连接总并发协调器 {self.host}:{self.port}：{exc}"
                ) from exc
            sock.settimeout(0.25)
            request = json.dumps(
                {"op": "acquire", "token": self._token},
                ensure_ascii=False,
            ).encode("utf-8")
            try:
                sock.sendall(request + b"\n")
            except OSError as exc:
                raise ConcurrencyLimitError(
                    f"无法向总并发协调器申请并发名额：{exc}"
                ) from exc
            buffer = b""
            while True:
                if stop_event is not None and stop_event.is_set():
                    raise PipelineCancelled("任务已停止")
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    continue
                except OSError as exc:
                    raise ConcurrencyLimitError(
                        f"等待总并发名额时连接失败：{exc}"
                    ) from exc
                if not chunk:
                    raise ConcurrencyLimitError(
                        "总并发协调器在授予名额前关闭了连接"
                    )
                buffer += chunk
                newline = buffer.find(b"\n")
                if newline < 0:
                    if len(buffer) > 65536:
                        raise ConcurrencyLimitError("总并发协调器响应过长")
                    continue
                try:
                    response = json.loads(
                        buffer[:newline].decode("utf-8", errors="replace")
                    )
                except (UnicodeError, ValueError) as exc:
                    raise ConcurrencyLimitError(
                        "总并发协调器返回了无法解析的响应"
                    ) from exc
                if not isinstance(response, dict) or not response.get("ok"):
                    message = (
                        response.get("error")
                        if isinstance(response, dict)
                        else ""
                    )
                    raise ConcurrencyLimitError(
                        str(message or "总并发协调器拒绝了并发申请")
                    )
                break
            yield
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


class ConcurrencyCoordinator:
    """Loopback permit server shared by all book workers of one backend."""

    def __init__(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self._active = 0
        self._waiters: list[tuple[asyncio.Future, asyncio.StreamWriter]] = []
        self._token = secrets.token_hex(32)
        self._server: asyncio.AbstractServer | None = None
        self._port = 0
        self._tasks: set[asyncio.Task[Any]] = set()
        self._writers: set[asyncio.StreamWriter] = set()
        self._closed = False

    @property
    def port(self) -> int:
        return self._port

    @property
    def active(self) -> int:
        return self._active

    def client_env(self) -> dict[str, str]:
        return {
            LIMITER_HOST_ENV: "127.0.0.1",
            LIMITER_PORT_ENV: str(self._port),
            LIMITER_TOKEN_ENV: self._token,
        }

    async def start(self) -> "ConcurrencyCoordinator":
        if self._server is not None:
            return self
        self._server = await asyncio.start_server(
            self._handle_client, "127.0.0.1", 0
        )
        sockets = self._server.sockets
        if not sockets:
            raise ConcurrencyLimitError("无法启动总并发协调器")
        self._port = int(sockets[0].getsockname()[1])
        return self

    def set_limit(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self._grant_waiters()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        server = self._server
        self._server = None
        if server is not None:
            server.close()
            with contextlib.suppress(Exception):
                await server.wait_closed()
        while self._waiters:
            waiter, _writer = self._waiters.pop(0)
            if not waiter.done():
                waiter.set_result(False)
        self._waiters.clear()
        for writer in list(self._writers):
            with contextlib.suppress(Exception):
                writer.close()
        tasks = [task for task in self._tasks if not task.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._active = 0

    def _grant_waiters(self) -> None:
        while (
            not self._closed
            and self._active < self._limit
            and self._waiters
        ):
            waiter, _writer = self._waiters.pop(0)
            if waiter.done():
                continue
            self._active += 1
            waiter.set_result(True)

    def _release(self) -> None:
        self._active = max(0, self._active - 1)
        self._grant_waiters()

    @staticmethod
    async def _reply(writer: asyncio.StreamWriter, payload: dict[str, Any]) -> None:
        writer.write(
            (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        )
        await writer.drain()

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        self._writers.add(writer)
        holding = False
        try:
            try:
                raw = await asyncio.wait_for(reader.readline(), timeout=5.0)
            except (asyncio.TimeoutError, ConnectionError, OSError):
                return
            if not raw:
                return
            try:
                request = json.loads(raw.decode("utf-8"))
            except (UnicodeError, ValueError):
                return
            if (
                not isinstance(request, dict)
                or request.get("op") != "acquire"
                or not secrets.compare_digest(
                    str(request.get("token") or ""), self._token
                )
            ):
                await self._reply(
                    writer, {"ok": False, "error": "总并发协调器认证失败"}
                )
                return
            if self._closed:
                await self._reply(
                    writer, {"ok": False, "error": "总并发协调器已停止"}
                )
                return
            if not self._waiters and self._active < self._limit:
                self._active += 1
                holding = True
                await self._reply(writer, {"ok": True})
                # The client holds this connection for the whole request.
                await reader.read(1)
                return

            waiter: asyncio.Future = asyncio.get_running_loop().create_future()
            self._waiters.append((waiter, writer))
            disconnect = asyncio.create_task(reader.read(1))
            try:
                done, _pending = await asyncio.wait(
                    {waiter, disconnect},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if waiter in done and waiter.result():
                    holding = True
                    if disconnect.done():
                        return
                    disconnect.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await disconnect
                    await self._reply(writer, {"ok": True})
                    await reader.read(1)
                    return
                # The client disconnected while queued, or the coordinator is
                # stopping.  If a grant raced with that close, release it now.
                self._remove_waiter(waiter)
                if waiter.done() and not waiter.cancelled() and waiter.result():
                    holding = True
                return
            finally:
                if not disconnect.done():
                    disconnect.cancel()
                    with contextlib.suppress(
                        asyncio.CancelledError, Exception
                    ):
                        await disconnect
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            if holding:
                self._release()
            if task is not None:
                self._tasks.discard(task)
            self._writers.discard(writer)
            with contextlib.suppress(Exception):
                writer.close()

    def _remove_waiter(self, waiter: asyncio.Future) -> None:
        for index, (pending, _writer) in enumerate(self._waiters):
            if pending is waiter:
                del self._waiters[index]
                break
        if not waiter.done():
            waiter.set_result(False)


_LOCAL_LIMITERS: dict[int, LocalConcurrencyLimiter] = {}
_LOCAL_LIMITERS_LOCK = threading.Lock()


def shared_local_limiter(limit: int) -> LocalConcurrencyLimiter:
    """Return the process-wide limiter for ``limit``."""

    value = max(1, int(limit))
    with _LOCAL_LIMITERS_LOCK:
        limiter = _LOCAL_LIMITERS.get(value)
        if limiter is None:
            limiter = LocalConcurrencyLimiter(value)
            _LOCAL_LIMITERS[value] = limiter
        return limiter


def make_request_limiter(default_limit: int) -> Any:
    """Use the backend coordinator when launched by the GUI, else a local pool."""

    host = (os.environ.get(LIMITER_HOST_ENV) or "").strip()
    port = (os.environ.get(LIMITER_PORT_ENV) or "").strip()
    token = (os.environ.get(LIMITER_TOKEN_ENV) or "").strip()
    if host or port or token:
        if not host or not port or not token:
            raise ConcurrencyLimitError(
                "总并发协调器环境变量不完整，无法启用跨书并发上限"
            )
        try:
            port_number = int(port)
        except ValueError as exc:
            raise ConcurrencyLimitError(
                f"总并发协调器端口无效：{port}"
            ) from exc
        if not 1 <= port_number <= 65535:
            raise ConcurrencyLimitError(f"总并发协调器端口无效：{port}")
        return RemoteConcurrencyLimiter(host, port_number, token)
    return shared_local_limiter(int(default_limit))
