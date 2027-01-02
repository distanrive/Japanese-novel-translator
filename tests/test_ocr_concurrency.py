from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from novel_translator.errors import PipelineCancelled
from novel_translator.ndlocr48_engine import NDLOCR48WorkerError
from novel_translator.ocr_engine import OcrEngineError
from novel_translator.pipeline import run_pipeline
from tests.support import (
    FakeOcrEngine,
    default_test_config,
    make_book_images,
    page_lines_for_book,
)


class SharedHookedEngine(FakeOcrEngine):
    """One thread-safe fake engine shared by all page lanes."""

    def __init__(self, pages, hook=None, actual_device: str = "cuda") -> None:
        super().__init__(pages)
        self.hook = hook
        self.actual_device = actual_device
        self._call_lock = threading.Lock()
        self.close_calls = 0

    def recognize(self, image_path: Path):
        name = Path(image_path).name
        if self.hook is not None:
            self.hook(name)
        with self._call_lock:
            self.calls.append(name)
        if name in self.pages:
            return list(self.pages[name])
        return []

    def close(self) -> None:
        self.close_calls += 1
        super().close()


class OcrLaneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.input_dir = root / "book"
        self.output_dir = root / "out"
        make_book_images(self.input_dir)
        self.manifest_path = self.output_dir / "work" / "manifest.json"
        # Pending pages in this synthetic book are 002, 003 and 004.

    def _config(self, lanes: int, **ocr_kwargs):
        config = default_test_config()
        config.ocr.lanes = lanes
        for key, value in ocr_kwargs.items():
            setattr(config.ocr, key, value)
        return config

    def _summary(self) -> dict:
        return json.loads(
            (
                self.output_dir / "work" / "reports" / "run_summary.json"
            ).read_text(encoding="utf-8")
        )

    def test_two_lanes_share_one_engine_overlap_and_finish_out_of_order(self) -> None:
        barrier = threading.Barrier(2, timeout=5.0)
        four_done = threading.Event()
        completion_order: list[str] = []
        order_lock = threading.Lock()
        created: list[SharedHookedEngine] = []
        factory_calls = 0
        events: list[tuple[str, str]] = []

        def hook(name: str) -> None:
            if name in {"002.jpg", "003.jpg"}:
                barrier.wait(timeout=5.0)
            if name == "002.jpg":
                if not four_done.wait(timeout=5.0):
                    raise AssertionError("page 004 did not complete first")
                with order_lock:
                    completion_order.append(name)
                return
            if name == "004.jpg":
                with order_lock:
                    completion_order.append(name)
                four_done.set()
                return
            with order_lock:
                completion_order.append(name)

        def factory(_cfg):
            nonlocal factory_calls
            factory_calls += 1
            engine = SharedHookedEngine(page_lines_for_book(), hook=hook)
            created.append(engine)
            return engine

        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            self._config(2),
            parse_only=True,
            ocr_engine_factory=factory,
            log_callback=lambda message, level: events.append((message, level)),
        )
        self.assertEqual(factory_calls, 1)
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].close_calls, 1)
        self.assertTrue(created[0].closed)
        self.assertEqual(
            sorted(created[0].calls),
            ["002.jpg", "003.jpg", "004.jpg"],
        )
        self.assertLess(
            completion_order.index("004.jpg"),
            completion_order.index("002.jpg"),
        )
        # The shared model topology must not emit the retired experimental
        # multi-worker CUDA warning.
        self.assertFalse(
            any(
                level == "WARN" and "实验性设置" in message
                for message, level in events
            )
        )
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        by_index = {int(page["index"]): page for page in manifest["pages"]}
        self.assertEqual(by_index[2]["ocr_status"], "done")
        self.assertEqual(by_index[3]["ocr_status"], "done")
        self.assertEqual(by_index[4]["ocr_status"], "done")
        markdown = result.jp_markdown.read_text(encoding="utf-8")
        self.assertLess(
            markdown.index("彼女は窓の外を見つめていた。"),
            markdown.index("その声はどこか懐かしかった。"),
        )
        summary = self._summary()["ocr"]
        self.assertEqual(summary["lanes"], 2)
        self.assertEqual(summary["lanes_used"], 2)
        self.assertEqual(summary["workers_used"], 1)
        self.assertTrue(summary["model_sharing"])
        self.assertEqual(summary["devices"], ["cuda"])
        self.assertNotIn("concurrency", summary)

    def test_lane_one_is_serial_and_uses_one_engine(self) -> None:
        active = 0
        max_active = 0
        lock = threading.Lock()
        created: list[SharedHookedEngine] = []

        def hook(_name: str) -> None:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.01)
            with lock:
                active -= 1

        def factory(_cfg):
            engine = SharedHookedEngine(page_lines_for_book(), hook=hook)
            created.append(engine)
            return engine

        run_pipeline(
            self.input_dir,
            self.output_dir,
            self._config(1),
            parse_only=True,
            ocr_engine_factory=factory,
        )
        self.assertEqual(len(created), 1)
        self.assertEqual(max_active, 1)
        summary = self._summary()["ocr"]
        self.assertEqual(summary["lanes"], 1)
        self.assertEqual(summary["lanes_used"], 1)
        self.assertEqual(summary["workers_used"], 1)

    def test_default_failure_stops_dispatch_and_keeps_inflight_success(self) -> None:
        entered_003 = threading.Event()
        release_003 = threading.Event()
        created: list[SharedHookedEngine] = []

        def factory(_cfg):
            def hook(name: str) -> None:
                if name == "002.jpg":
                    if not entered_003.wait(timeout=5.0):
                        raise AssertionError("page 003 was never in flight")
                    raise RuntimeError("simulated OCR failure")
                if name == "003.jpg":
                    entered_003.set()
                    if not release_003.wait(timeout=5.0):
                        raise AssertionError("test did not release page 003")

            engine = SharedHookedEngine(page_lines_for_book(), hook=hook)
            created.append(engine)
            return engine

        def release_after_failure_recorded() -> None:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if self.manifest_path.exists():
                    try:
                        manifest = json.loads(
                            self.manifest_path.read_text(encoding="utf-8")
                        )
                        page = next(
                            item
                            for item in manifest["pages"]
                            if int(item["index"]) == 2
                        )
                        if page.get("export_status") == "failed":
                            time.sleep(0.1)
                            release_003.set()
                            return
                    except (OSError, ValueError, StopIteration):
                        pass
                time.sleep(0.02)
            release_003.set()

        monitor = threading.Thread(
            target=release_after_failure_recorded, daemon=True
        )
        monitor.start()
        with self.assertRaises(OcrEngineError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self._config(2),
                parse_only=True,
                ocr_engine_factory=factory,
                continue_on_page_error=False,
            )
        monitor.join(timeout=5.0)
        self.assertIn("第 2 页 OCR 失败", str(context.exception))
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].closed)
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        by_index = {int(page["index"]): page for page in manifest["pages"]}
        self.assertEqual(by_index[2]["export_status"], "failed")
        self.assertEqual(by_index[3]["ocr_status"], "done")
        self.assertEqual(by_index[4]["ocr_status"], "pending")

    def test_continue_mode_restarts_lane_on_same_shared_engine(self) -> None:
        failed_once = threading.Event()
        created: list[SharedHookedEngine] = []
        failure_lock = threading.Lock()
        events: list[tuple[str, str]] = []

        def factory(_cfg):
            def hook(name: str) -> None:
                if name == "002.jpg":
                    with failure_lock:
                        if not failed_once.is_set():
                            failed_once.set()
                            raise RuntimeError("simulated page-local failure")

            engine = SharedHookedEngine(page_lines_for_book(), hook=hook)
            created.append(engine)
            return engine

        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            self._config(2),
            parse_only=True,
            ocr_engine_factory=factory,
            continue_on_page_error=True,
            log_callback=lambda message, level: events.append((message, level)),
        )
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].closed)
        self.assertTrue(
            any(
                level == "WARN" and "第 2 页 OCR 失败" in message
                for message, level in events
            )
        )
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        by_index = {int(page["index"]): page for page in manifest["pages"]}
        self.assertEqual(by_index[2]["export_status"], "failed")
        self.assertEqual(by_index[3]["ocr_status"], "done")
        self.assertEqual(by_index[4]["ocr_status"], "done")
        summary = self._summary()["ocr"]
        self.assertEqual(summary["workers_used"], 1)
        self.assertEqual(summary["lanes_used"], 2)
        markdown = result.jp_markdown.read_text(encoding="utf-8")
        self.assertIn("その声はどこか懐かしかった。", markdown)
        self.assertNotIn("彼女は窓の外を見つめていた。", markdown)

    def test_worker_fatal_error_is_not_skipped_even_in_continue_mode(self) -> None:
        created: list[SharedHookedEngine] = []

        def factory(_cfg):
            def hook(name: str) -> None:
                if name == "002.jpg":
                    raise NDLOCR48WorkerError("simulated worker crash")

            engine = SharedHookedEngine(page_lines_for_book(), hook=hook)
            created.append(engine)
            return engine

        with self.assertRaises(OcrEngineError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self._config(2),
                parse_only=True,
                ocr_engine_factory=factory,
                continue_on_page_error=True,
            )
        self.assertIn("OCR 进程故障", str(context.exception))
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].closed)
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        by_index = {int(page["index"]): page for page in manifest["pages"]}
        self.assertEqual(by_index[2]["ocr_status"], "pending")
        self.assertNotEqual(by_index[2].get("export_status"), "failed")

    def test_initialization_failure_is_not_retried_as_a_second_worker(self) -> None:
        calls = 0

        def factory(_cfg):
            nonlocal calls
            calls += 1
            raise OcrEngineError("simulated shared worker initialization failure")

        with self.assertRaises(OcrEngineError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self._config(2),
                parse_only=True,
                ocr_engine_factory=factory,
            )
        self.assertIn("simulated shared worker initialization failure", str(context.exception))
        self.assertEqual(calls, 1)

    def test_keyboard_interrupt_from_shared_engine_startup_is_not_swallowed(self) -> None:
        calls = 0

        def factory(_cfg):
            nonlocal calls
            calls += 1
            raise KeyboardInterrupt("simulated interrupt")

        with self.assertRaises(KeyboardInterrupt):
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self._config(2),
                parse_only=True,
                ocr_engine_factory=factory,
            )
        self.assertEqual(calls, 1)

    def test_cancellation_closes_shared_engine_and_leaves_pages_pending(self) -> None:
        stop_event = threading.Event()
        started = 0
        started_lock = threading.Lock()
        both_started = threading.Event()
        created: list[SharedHookedEngine] = []

        def factory(_cfg):
            def hook(_name: str) -> None:
                nonlocal started
                with started_lock:
                    started += 1
                    if started >= 2:
                        both_started.set()
                if not stop_event.wait(timeout=5.0):
                    raise AssertionError("stop event was never set")
                raise PipelineCancelled("任务已停止")

            engine = SharedHookedEngine(page_lines_for_book(), hook=hook)
            created.append(engine)
            return engine

        captured: dict[str, BaseException] = {}

        def runner() -> None:
            try:
                run_pipeline(
                    self.input_dir,
                    self.output_dir,
                    self._config(2),
                    parse_only=True,
                    ocr_engine_factory=factory,
                    stop_event=stop_event,
                )
            except BaseException as exc:  # noqa: BLE001
                captured["error"] = exc

        thread = threading.Thread(target=runner, daemon=True)
        thread.start()
        self.assertTrue(both_started.wait(timeout=5.0))
        stop_event.set()
        thread.join(timeout=10.0)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(captured.get("error"), PipelineCancelled)
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].closed)
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        by_index = {int(page["index"]): page for page in manifest["pages"]}
        for index in (2, 3, 4):
            self.assertEqual(by_index[index]["ocr_status"], "pending")
            self.assertFalse(
                (
                    self.output_dir
                    / "work"
                    / "ocr_raw"
                    / f"page_{index:04d}.json"
                ).exists()
            )

    def test_all_cpu_lanes_warn_about_contention(self) -> None:
        events: list[tuple[str, str]] = []
        created: list[SharedHookedEngine] = []

        def factory(_cfg):
            engine = SharedHookedEngine(
                page_lines_for_book(), actual_device="cpu"
            )
            created.append(engine)
            return engine

        run_pipeline(
            self.input_dir,
            self.output_dir,
            self._config(2),
            parse_only=True,
            ocr_engine_factory=factory,
            log_callback=lambda message, level: events.append((message, level)),
        )
        self.assertEqual(len(created), 1)
        self.assertTrue(
            any(
                level == "WARN" and "CPU" in message and "lane" in message
                for message, level in events
            )
        )

    def test_page_failure_warning_sanitizes_local_path(self) -> None:
        created: list[SharedHookedEngine] = []

        def factory(_cfg):
            def hook(name: str) -> None:
                if name == "002.jpg":
                    raise RuntimeError(
                        f"cannot read image file '{self.input_dir / name}'"
                    )

            engine = SharedHookedEngine(page_lines_for_book(), hook=hook)
            created.append(engine)
            return engine

        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            self._config(2),
            parse_only=True,
            ocr_engine_factory=factory,
            continue_on_page_error=True,
        )
        self.assertEqual(len(created), 1)
        self.assertTrue(result.jp_markdown.exists())
        logs_dir = self.output_dir / "work" / "logs"
        normal = (logs_dir / "run.log").read_text(encoding="utf-8")
        detail = (logs_dir / "run_detail.log").read_text(encoding="utf-8")
        self.assertIn("第 2 页 OCR 失败", normal)
        self.assertIn("<本地路径>", normal)
        self.assertNotIn(str(self.input_dir), normal)
        self.assertIn("OCR 失败原始错误（第 2 页）", detail)
        self.assertTrue(
            any(
                "OCR 失败原始错误（第 2 页）" in line
                and str(self.input_dir) in line
                for line in detail.splitlines()
            )
        )

    def test_cancellation_keeps_completed_page_and_leaves_inflight_pending(self) -> None:
        stop_event = threading.Event()
        started_003 = threading.Event()
        created: list[SharedHookedEngine] = []

        def factory(_cfg):
            def hook(name: str) -> None:
                if name == "003.jpg":
                    started_003.set()
                    if not stop_event.wait(timeout=5.0):
                        raise AssertionError("stop event was never set")
                    raise PipelineCancelled("任务已停止")

            engine = SharedHookedEngine(page_lines_for_book(), hook=hook)
            created.append(engine)
            return engine

        captured: dict[str, BaseException] = {}

        def runner() -> None:
            try:
                run_pipeline(
                    self.input_dir,
                    self.output_dir,
                    self._config(2),
                    parse_only=True,
                    ocr_engine_factory=factory,
                    stop_event=stop_event,
                )
            except BaseException as exc:  # noqa: BLE001
                captured["error"] = exc

        thread = threading.Thread(target=runner, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5.0
        page_two_done = False
        while time.monotonic() < deadline:
            if started_003.is_set() and self.manifest_path.exists():
                try:
                    manifest = json.loads(
                        self.manifest_path.read_text(encoding="utf-8")
                    )
                    by_index = {
                        int(page["index"]): page for page in manifest["pages"]
                    }
                    page_two_done = by_index[2].get("ocr_status") == "done"
                except (OSError, ValueError):
                    pass
            if page_two_done:
                break
            time.sleep(0.02)
        self.assertTrue(page_two_done, "page 002 was not completed before cancel")
        stop_event.set()
        thread.join(timeout=10.0)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(captured.get("error"), PipelineCancelled)
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].closed)
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        by_index = {int(page["index"]): page for page in manifest["pages"]}
        self.assertEqual(by_index[2]["ocr_status"], "done")
        self.assertTrue(
            (
                self.output_dir / "work" / "ocr_raw" / "page_0002.json"
            ).exists()
        )
        self.assertEqual(by_index[3]["ocr_status"], "pending")
        self.assertFalse(
            (
                self.output_dir / "work" / "ocr_raw" / "page_0003.json"
            ).exists()
        )


if __name__ == "__main__":
    unittest.main()
