from __future__ import annotations

import asyncio
import os
import threading
import time
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock

import httpx

from novel_translator.api_client import ApiClient
from novel_translator.concurrency import (
    LIMITER_HOST_ENV,
    LIMITER_PORT_ENV,
    LIMITER_TOKEN_ENV,
    ConcurrencyCoordinator,
    ConcurrencyLimitError,
    LocalConcurrencyLimiter,
    RemoteConcurrencyLimiter,
    make_request_limiter,
)
from novel_translator.errors import ApiError, PipelineCancelled


class LocalConcurrencyLimiterTests(unittest.TestCase):
    def test_limit_blocks_until_a_slot_is_released(self) -> None:
        limiter = LocalConcurrencyLimiter(1)
        entered = threading.Event()
        release = threading.Event()
        acquired: list[int] = []

        def worker(index: int) -> None:
            with limiter.acquire():
                acquired.append(index)
                entered.set()
                release.wait(2)

        with limiter.acquire():
            thread = threading.Thread(target=worker, args=(1,), daemon=True)
            thread.start()
            self.assertFalse(entered.wait(0.1))
            self.assertEqual(acquired, [])
        self.assertTrue(entered.wait(1))
        self.assertEqual(acquired, [1])
        release.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_waiting_for_a_slot_honors_cancellation(self) -> None:
        limiter = LocalConcurrencyLimiter(1)
        stop = threading.Event()
        with limiter.acquire():
            def waiter() -> None:
                with self.assertRaises(PipelineCancelled):
                    with limiter.acquire(stop):
                        pass

            thread = threading.Thread(target=waiter, daemon=True)
            thread.start()
            time.sleep(0.05)
            stop.set()
            thread.join(2)
            self.assertFalse(thread.is_alive())


def _enter(client, stop_event=None):
    slot = client.acquire(stop_event)
    slot.__enter__()
    return slot


def _exit(slot) -> None:
    slot.__exit__(None, None, None)


def _enter_outcome(client, stop_event=None):
    try:
        return "ok", _enter(client, stop_event)
    except Exception as exc:  # noqa: BLE001 - returned to the async test
        return type(exc).__name__, exc


class CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.coordinator = ConcurrencyCoordinator(1)
        await self.coordinator.start()
        self.addAsyncCleanup(self.coordinator.close)
        env = self.coordinator.client_env()
        self.client = RemoteConcurrencyLimiter(
            env[LIMITER_HOST_ENV],
            int(env[LIMITER_PORT_ENV]),
            env[LIMITER_TOKEN_ENV],
        )

    async def _wait_active(self, expected: int) -> None:
        for _ in range(100):
            if self.coordinator.active == expected:
                return
            await asyncio.sleep(0.01)
        self.fail(f"coordinator active={self.coordinator.active}, expected {expected}")

    async def test_waiter_receives_slot_after_release_and_limit_can_rise(self) -> None:
        first = await asyncio.to_thread(_enter, self.client)
        await self._wait_active(1)
        other_client = RemoteConcurrencyLimiter(
            self.client.host, self.client.port, self.client._token
        )
        waiter = asyncio.create_task(asyncio.to_thread(_enter, other_client))
        await asyncio.sleep(0.12)
        self.assertFalse(waiter.done())
        await asyncio.to_thread(_exit, first)
        second = await asyncio.wait_for(waiter, 2)
        await self._wait_active(1)
        await asyncio.to_thread(_exit, second)
        await self._wait_active(0)

        self.coordinator.set_limit(2)
        one = await asyncio.to_thread(_enter, self.client)
        two = await asyncio.to_thread(_enter, self.client)
        await self._wait_active(2)
        await asyncio.to_thread(_exit, one)
        await asyncio.to_thread(_exit, two)
        await self._wait_active(0)

    async def test_invalid_token_is_rejected_without_holding_a_slot(self) -> None:
        bad = RemoteConcurrencyLimiter(self.client.host, self.client.port, "wrong")
        outcome, value = await asyncio.to_thread(_enter_outcome, bad)
        self.assertEqual(outcome, "ConcurrencyLimitError")
        self.assertIsInstance(value, ConcurrencyLimitError)
        await self._wait_active(0)

    async def test_cancelled_waiter_releases_its_connection_and_stays_queued_free(self) -> None:
        first = await asyncio.to_thread(_enter, self.client)
        stop = threading.Event()
        waiter = asyncio.create_task(asyncio.to_thread(_enter_outcome, self.client, stop))
        await asyncio.sleep(0.1)
        self.assertFalse(waiter.done())
        stop.set()
        outcome, value = await asyncio.wait_for(waiter, 2)
        self.assertEqual(outcome, "PipelineCancelled")
        self.assertIsInstance(value, PipelineCancelled)
        await self._wait_active(1)
        await asyncio.to_thread(_exit, first)
        await self._wait_active(0)

    async def test_incomplete_coordinator_environment_fails_instead_of_using_local_pool(self) -> None:
        with mock.patch.dict(
            os.environ,
            {LIMITER_HOST_ENV: "127.0.0.1", LIMITER_PORT_ENV: "", LIMITER_TOKEN_ENV: "x"},
            clear=False,
        ):
            with self.assertRaises(ConcurrencyLimitError):
                make_request_limiter(256)


class _RecordingLimiter:
    def __init__(self) -> None:
        self.events: list[str] = []

    @contextmanager
    def acquire(self, _stop_event=None):
        self.events.append("acquire")
        try:
            yield
        finally:
            self.events.append("release")


class ApiClientLimiterTests(unittest.TestCase):
    def _client(self, limiter) -> ApiClient:
        client = ApiClient(
            "test-key",
            base_url="http://127.0.0.1:1/v1",
            model="deepseek-flash",
            retries=0,
            limiter=limiter,
        )
        self.addCleanup(client.close)
        return client

    def test_request_acquires_and_releases_the_global_slot_even_on_failure(self) -> None:
        limiter = _RecordingLimiter()
        client = self._client(limiter)
        response = SimpleNamespace(status_code=200)
        with mock.patch.object(client._client, "request", return_value=response):
            self.assertIs(
                client._request("POST", "http://127.0.0.1:1/v1/chat/completions"),
                response,
            )
        self.assertEqual(limiter.events, ["acquire", "release"])

        with mock.patch.object(
            client._client, "request", side_effect=httpx.ReadTimeout("timed out")
        ):
            with self.assertRaises(ApiError) as context:
                client._request("POST", "http://127.0.0.1:1/v1/chat/completions")
        self.assertEqual(context.exception.kind, "timeout")
        self.assertEqual(limiter.events, ["acquire", "release", "acquire", "release"])

    def test_limiter_unavailable_is_reported_as_retryable_api_error(self) -> None:
        class UnavailableLimiter:
            @contextmanager
            def acquire(self, _stop_event=None):
                raise ConcurrencyLimitError("协调器未启动")
                yield

        client = self._client(UnavailableLimiter())
        with self.assertRaises(ApiError) as context:
            client._request("POST", "http://127.0.0.1:1/v1/chat/completions")
        self.assertEqual(context.exception.kind, "concurrency")
        self.assertTrue(context.exception.retryable)

    def test_from_config_uses_remote_limiter_when_backend_environment_is_present(self) -> None:
        from novel_translator.config import AppConfig

        config = AppConfig().normalize()
        with mock.patch.dict(
            os.environ,
            {
                LIMITER_HOST_ENV: "127.0.0.1",
                LIMITER_PORT_ENV: "1",
                LIMITER_TOKEN_ENV: "test-token",
            },
            clear=False,
        ):
            client = ApiClient.from_config(config, "test-key")
            self.addCleanup(client.close)
            self.assertIsInstance(client._limiter, RemoteConcurrencyLimiter)


if __name__ == "__main__":
    unittest.main()
