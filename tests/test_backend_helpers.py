from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from novel_translator.api_providers import PROVIDERS
from novel_translator.config import AppConfig, load_config, save_config

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "godot_gui" / "backend" / "main.py"


def load_backend_module():
    name = "jnt_backend_under_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, BACKEND)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class BackendHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.backend = load_backend_module()

    def test_worker_env_uses_saved_key_override_not_provider_env_name(self) -> None:
        backend = self.backend
        manager = backend.JobManager(backend.Hub())
        config = AppConfig().normalize()
        config.api.provider = "openai"
        blank_env = {name: "" for spec in PROVIDERS for name in spec.env_vars}
        with mock.patch.dict(
            os.environ,
            {
                **blank_env,
                "DEEPSEEK_API_KEY": "sk-env-decoy-ds",
                "OPENAI_API_KEY": "sk-env-decoy-openai",
                "NOVEL_TRANSLATOR_API_KEY": "stale-override",
            },
            clear=False,
        ):
            with mock.patch.object(backend, "load_config", return_value=config), mock.patch.object(
                backend, "stored_api_key", return_value="sk-stored-openai"
            ):
                env = manager._worker_env()
            self.assertEqual(env["NOVEL_TRANSLATOR_API_KEY"], "sk-stored-openai")
            self.assertEqual(env["DEEPSEEK_API_KEY"], "sk-env-decoy-ds")
            self.assertEqual(env["OPENAI_API_KEY"], "sk-env-decoy-openai")

            with mock.patch.object(backend, "load_config", return_value=config), mock.patch.object(
                backend, "stored_api_key", return_value=""
            ):
                env = manager._worker_env()
            # Without a saved key the inherited override/custom-provider env is
            # preserved instead of being stripped, so custom endpoints work.
            self.assertEqual(env["NOVEL_TRANSLATOR_API_KEY"], "stale-override")
            self.assertEqual(env["OPENAI_API_KEY"], "sk-env-decoy-openai")

    def test_api_draft_does_not_mutate_saved_config(self) -> None:
        backend = self.backend
        saved = AppConfig().normalize()
        draft = backend._api_draft_config(
            saved,
            {
                "provider": "deepseek",
                "protocol": "openai_chat",
                "base_url": "http://127.0.0.1:1/v1",
                "model": "deepseek-v4-pro",
            },
        )
        self.assertEqual(draft.api.provider, "deepseek")
        self.assertEqual(draft.api.protocol, "openai_chat")
        self.assertEqual(draft.api.base_url, "http://127.0.0.1:1/v1")
        self.assertEqual(draft.api.model, "deepseek-v4-pro")
        self.assertEqual(saved.api.provider, "deepseek")
        self.assertEqual(saved.api.base_url, "https://api.deepseek.com")
        self.assertEqual(saved.api.model, "deepseek-flash")
        # An old non-DeepSeek provider draft is reset to DeepSeek's standard
        # settings instead of silently calling the other vendor's endpoint.
        legacy = backend._api_draft_config(
            saved,
            {
                "provider": "openai",
                "protocol": "openai_responses",
                "base_url": "https://api.openai.com/v1",
                "model": "gpt-4o-mini",
            },
        )
        self.assertEqual(legacy.api.provider, "deepseek")
        self.assertEqual(legacy.api.protocol, "openai_chat")
        self.assertEqual(legacy.api.base_url, "https://api.deepseek.com")
        self.assertEqual(legacy.api.model, "deepseek-flash")

    def test_job_snapshot_never_contains_secrets_and_worker_env_uses_frozen_keys(self) -> None:
        backend = self.backend
        config = AppConfig().normalize()
        config.api.api_key_encrypted = "cipher-old"
        config.api.api_keys_encrypted = {"deepseek": "cipher-old", "openai": "cipher-two"}
        payload = backend._job_config_snapshot_payload(config)
        self.assertEqual(payload["api"]["api_key_encrypted"], "")
        self.assertEqual(payload["api"]["api_keys_encrypted"], {})
        self.assertNotIn("cipher-old", json.dumps(payload))
        self.assertNotIn("cipher-two", json.dumps(payload))

        manager = backend.JobManager(backend.Hub())
        job = backend.Job(
            "folder",
            Path("input"),
            Path("output"),
            {},
            config_snapshot_path="snapshot.json",
            api_key="key-main-frozen",
            merge_api_key="key-merge-frozen",
        )
        with mock.patch.dict(
            os.environ,
            {
                "DEEPSEEK_API_KEY": "sk-current-env",
                "NOVEL_TRANSLATOR_API_KEY": "sk-inherited",
            },
            clear=False,
        ):
            env = manager._worker_env(job)
        self.assertEqual(env[backend.API_KEY_OVERRIDE_ENV], "key-main-frozen")
        self.assertEqual(env[backend.MERGE_API_KEY_ENV], "key-merge-frozen")
        self.assertEqual(env["JNT_PARENT_GUARD"], "1")

    def test_glossary_phase_progress_sits_between_clean_and_translate(self) -> None:
        backend = self.backend
        self.assertEqual(backend._phase_percent("clean", 1, 1), 66.0)
        self.assertGreaterEqual(backend._phase_percent("glossary", 0, 1), 66.0)
        self.assertGreater(backend._phase_percent("glossary", 1, 1), 66.0)
        self.assertGreaterEqual(backend._phase_percent("translate", 0, 1), backend._phase_percent("glossary", 1, 1))
        self.assertGreater(backend._phase_percent("translate", 1, 1), backend._phase_percent("glossary", 1, 1))
        self.assertEqual(backend._phase_percent("merge", 0, 1), 94.0)
        self.assertEqual(backend._phase_percent("merge", 1, 2), 94.0)
        self.assertEqual(backend._phase_percent("export", 1, 1), 99.0)
        self.assertEqual(backend._phase_percent("done", 1, 1), 100.0)


class _RecordingHub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def broadcast(self, payload: dict) -> None:
        self.events.append(payload)


class JobManagerRobustnessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.backend = load_backend_module()
        self.temp = tempfile.TemporaryDirectory(prefix="jnt_job_test_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config_path = self.root / "config.json"
        self._save_config("deepseek-v4-pro")
        patcher = mock.patch.object(self.backend, "CONFIG_PATH", self.config_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _save_config(self, model: str) -> None:
        config = AppConfig().normalize()
        config.api.model = model
        save_config(config, self.config_path)

    def _make_folder(self, name: str) -> str:
        folder = self.root / name
        folder.mkdir()
        (folder / "001.jpg").write_bytes(b"x")
        return str(folder)

    async def _wait_for(self, predicate, timeout: float = 3.0) -> None:
        for _ in range(int(timeout / 0.01)):
            if predicate():
                return
            await asyncio.sleep(0.01)
        self.fail("timed out waiting for job state")

    async def test_debug_logs_are_not_broadcast_to_gui(self) -> None:
        hub = _RecordingHub()
        manager = self.backend.JobManager(hub)
        job = self.backend.Job(
            "book", self.root / "book", self.root / "out", {}
        )
        await manager._log(job, "DEBUG", "routine noise")
        await manager._log(job, "WARN", "visible warning")
        self.assertEqual(
            [(event["level"], event["line"]) for event in hub.events],
            [("WARN", "visible warning")],
        )

    async def test_job_progress_reports_stage_percent_without_changing_total(self) -> None:
        hub = _RecordingHub()
        manager = self.backend.JobManager(hub)
        job = self.backend.Job(
            "book", self.root / "book", self.root / "out", {}
        )
        await manager._handle_event(
            job,
            json.dumps(
                {
                    "kind": "progress",
                    "phase": "translate",
                    "current": 1,
                    "total": 1,
                    "message": "翻译完成",
                }
            ),
        )
        await manager._handle_event(
            job,
            json.dumps(
                {
                    "kind": "progress",
                    "phase": "merge",
                    "current": 1,
                    "total": 2,
                    "message": "段落合并 1 / 2 批",
                }
            ),
        )
        progress_events = [
            event for event in hub.events if event.get("type") == "job_progress"
        ]
        self.assertEqual(len(progress_events), 2)
        self.assertEqual(progress_events[0]["phase"], "translate")
        self.assertEqual(progress_events[0]["phase_percent"], 100.0)
        self.assertEqual(progress_events[1]["phase"], "merge")
        self.assertEqual(progress_events[1]["phase_percent"], 50.0)
        # The queue column's overall percentage stays at 94% during merge.
        self.assertEqual(progress_events[1]["percent"], 94.0)
        self.assertEqual(job.row_status, "translate")

    async def test_queued_job_uses_enqueue_time_config_snapshot(self) -> None:
        hub = _RecordingHub()
        manager = self.backend.JobManager(hub)
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        snapshots: list[dict] = []
        models: list[str] = []

        async def fake_run_job(job) -> None:
            snapshot = json.loads(Path(job.config_snapshot_path).read_text(encoding="utf-8"))
            snapshots.append(snapshot)
            models.append(load_config(job.config_snapshot_path).api.model)
            if len(models) == 1:
                first_started.set()
                await release_first.wait()
            await manager._finish_job(job, "done", True, 0)

        manager._run_job = fake_run_job
        first = self._make_folder("first")
        second = self._make_folder("second")
        err, _ = await manager.start(first, {"parse_only": True})
        self.assertEqual(err, "")
        await asyncio.wait_for(first_started.wait(), 2)
        err, _ = await manager.start(second, {"parse_only": True})
        self.assertEqual(err, "")
        self.assertTrue(manager.has_active_jobs())

        self._save_config("deepseek-flash")
        release_first.set()
        await self._wait_for(lambda: len(models) >= 2)
        self.assertEqual(models, ["deepseek-v4-pro", "deepseek-v4-pro"])
        self.assertEqual(snapshots[0]["api"]["api_keys_encrypted"], {})
        self.assertEqual(snapshots[0]["api"]["api_key_encrypted"], "")
        self.assertEqual(manager._jobs[first].lifecycle, "done")
        self.assertEqual(manager._jobs[second].lifecycle, "done")
        self.assertFalse(manager.has_active_jobs())
        await manager.shutdown()

    async def test_unexpected_job_error_does_not_stall_queue(self) -> None:
        hub = _RecordingHub()
        manager = self.backend.JobManager(hub)
        calls: list[str] = []
        second_finished = asyncio.Event()

        async def fake_run_job(job) -> None:
            calls.append(job.path)
            if len(calls) == 1:
                raise RuntimeError("simulated runner failure")
            await manager._finish_job(job, "done", True, 0)
            second_finished.set()

        manager._run_job = fake_run_job
        first = self._make_folder("first")
        second = self._make_folder("second")
        self.assertEqual((await manager.start(first, {"parse_only": True}))[0], "")
        self.assertEqual((await manager.start(second, {"parse_only": True}))[0], "")
        await asyncio.wait_for(second_finished.wait(), 2)
        self.assertEqual(calls, [first, second])
        failed = manager._jobs[first]
        self.assertFalse(failed.active)
        self.assertEqual(failed.lifecycle, "error")
        self.assertIn("simulated runner failure", failed.error)
        self.assertEqual(manager._jobs[second].lifecycle, "done")
        self.assertTrue(
            any(
                event.get("type") == "job_finished"
                and event.get("path") == first
                and event.get("ok") is False
                for event in hub.events
            )
        )
        self.assertIsNone(manager._current)
        await manager.shutdown()

    async def test_model_prepare_is_single_flight(self) -> None:
        backend = self.backend
        self.addCleanup(setattr, backend, "_model_prepare_task", None)
        for backend_name, prepare_name in (("ndlocr48", "prepare_ndlocr48"),):
            calls: list[int] = []
            started = threading.Event()
            release = threading.Event()

            def slow_prepare(_config):
                calls.append(1)
                started.set()
                release.wait(3)
                return {"ready": True, "models": []}

            config = AppConfig().normalize()
            config.ocr.backend = backend_name
            backend._model_prepare_task = None
            with mock.patch.object(backend, prepare_name, slow_prepare):
                first = asyncio.create_task(backend._prepare_models_shared(config))
                await asyncio.to_thread(started.wait, 2)
                second = asyncio.create_task(backend._prepare_models_shared(config))
                await asyncio.sleep(0.02)
                self.assertFalse(second.done())
                release.set()
                result_one, result_two = await asyncio.gather(first, second)
            self.assertEqual(len(calls), 1, backend_name)
            self.assertEqual(result_one, {"ready": True, "models": []})
            self.assertEqual(result_two, result_one)


if __name__ == "__main__":
    unittest.main()
