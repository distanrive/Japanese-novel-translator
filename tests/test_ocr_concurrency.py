from __future__ import annotations

import itertools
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


class HookedEngine(FakeOcrEngine):
    """Fake engine with a per-recognition hook (runs before recording)."""

    def __init__(self, pages, hook=None) -> None:
        super().__init__(pages)
        self.hook = hook

    def recognize(self, image_path: Path):
        if self.hook is not None:
            self.hook(Path(image_path).name)
        result = super().recognize(image_path)
        return result


class OcrConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.input_dir = root / "book"
        self.output_dir = root / "out"
        make_book_images(self.input_dir)
        self.manifest_path = self.output_dir / "work" / "manifest.json"
        # Pending pages in this synthetic book are 002, 003 and 004.

    def _config(self, concurrency: int, **ocr_kwargs):
        config = default_test_config()
        config.ocr.concurrency = concurrency
        for key, value in ocr_kwargs.items():
            setattr(config.ocr, key, value)
        return config

    def test_two_workers_overlap_and_later_page_may_finish_first(self) -> None:
        barrier = threading.Barrier(2, timeout=5.0)
        four_done = threading.Event()
        completion_order: list[str] = []
        order_lock = threading.Lock()
        created: list[FakeOcrEngine] = []
        factory_calls = 0

        def factory(_cfg):
            nonlocal factory_calls
            factory_calls += 1
            first = {"flag": True}

            def per_engine_hook(name: str) -> None:
                # Only the first call on each engine waits at the barrier.  Both
                # engines must be inside recognize() at the same time, proving
                # the pages are really in flight concurrently.
                if first["flag"]:
                    first["flag"] = False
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

            engine = HookedEngine(page_lines_for_book(), hook=per_engine_hook)
            created.append(engine)
            return engine

        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            self._config(2),
            parse_only=True,
            ocr_engine_factory=factory,
        )
        self.assertEqual(factory_calls, 2)
        self.assertEqual(len(created), 2)
        self.assertTrue(all(engine.closed for engine in created))
        self.assertEqual(
            sorted(call for engine in created for call in engine.calls),
            ["002.jpg", "003.jpg", "004.jpg"],
        )
        self.assertLess(
            completion_order.index("004.jpg"),
            completion_order.index("002.jpg"),
        )
        # Completion order must not leak into manifest or document order.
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
        summary = json.loads(
            (
                self.output_dir / "work" / "reports" / "run_summary.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(summary["ocr"]["concurrency"], 2)
        self.assertEqual(summary["ocr"]["workers_used"], 2)

    def test_default_failure_stops_dispatch_and_keeps_inflight_success(self) -> None:
        entered_003 = threading.Event()
        release_003 = threading.Event()
        created: list[FakeOcrEngine] = []

        def factory(_cfg):
            def per_engine_hook(name: str) -> None:
                if name == "002.jpg":
                    if not entered_003.wait(timeout=5.0):
                        raise AssertionError("page 003 was never in flight")
                    raise RuntimeError("simulated OCR failure")
                if name == "003.jpg":
                    entered_003.set()
                    if not release_003.wait(timeout=5.0):
                        raise AssertionError("test did not release page 003")

            engine = HookedEngine(page_lines_for_book(), hook=per_engine_hook)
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
        self.assertTrue(all(engine.closed for engine in created))
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        by_index = {int(page["index"]): page for page in manifest["pages"]}
        self.assertEqual(by_index[2]["export_status"], "failed")
        self.assertEqual(by_index[3]["ocr_status"], "done")
        self.assertEqual(by_index[4]["ocr_status"], "pending")

    def test_continue_mode_restarts_lane_and_processes_remaining_pages(self) -> None:
        failed_once = threading.Event()
        created: list[FakeOcrEngine] = []
        failure_lock = threading.Lock()

        def factory(_cfg):
            def per_engine_hook(name: str) -> None:
                if name == "002.jpg":
                    with failure_lock:
                        if not failed_once.is_set():
                            failed_once.set()
                            raise RuntimeError("simulated page-local failure")

            engine = HookedEngine(page_lines_for_book(), hook=per_engine_hook)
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
        self.assertEqual(len(created), 2)
        self.assertTrue(all(engine.closed for engine in created))
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        by_index = {int(page["index"]): page for page in manifest["pages"]}
        self.assertEqual(by_index[2]["export_status"], "failed")
        self.assertEqual(by_index[3]["ocr_status"], "done")
        self.assertEqual(by_index[4]["ocr_status"], "done")
        markdown = result.jp_markdown.read_text(encoding="utf-8")
        self.assertIn("その声はどこか懐かしかった。", markdown)
        self.assertNotIn("彼女は窓の外を見つめていた。", markdown)

    def test_worker_fatal_error_is_not_skipped_even_in_continue_mode(self) -> None:
        created: list[FakeOcrEngine] = []

        def factory(_cfg):
            def per_engine_hook(name: str) -> None:
                if name == "002.jpg":
                    raise NDLOCR48WorkerError("simulated worker crash")

            engine = HookedEngine(page_lines_for_book(), hook=per_engine_hook)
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
        self.assertTrue(all(engine.closed for engine in created))
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        by_index = {int(page["index"]): page for page in manifest["pages"]}
        self.assertEqual(by_index[2]["ocr_status"], "pending")
        self.assertNotEqual(by_index[2].get("export_status"), "failed")

    def test_initialization_failure_closes_successful_sibling(self) -> None:
        counter = itertools.count()
        counter_lock = threading.Lock()
        created: list[FakeOcrEngine] = []

        def factory(_cfg):
            with counter_lock:
                position = next(counter)
            if position == 1:
                raise OcrEngineError("simulated worker initialization failure")
            engine = FakeOcrEngine(page_lines_for_book())
            created.append(engine)
            return engine

        with self.assertRaises(OcrEngineError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self._config(2),
                parse_only=True,
                ocr_engine_factory=factory,
            )
        self.assertIn("simulated worker initialization failure", str(context.exception))
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].closed)

    def test_cancellation_closes_all_engines_and_leaves_pages_pending(self) -> None:
        stop_event = threading.Event()
        started = 0
        started_lock = threading.Lock()
        both_started = threading.Event()
        created: list[FakeOcrEngine] = []

        def factory(_cfg):
            def per_engine_hook(name: str) -> None:
                nonlocal started
                with started_lock:
                    started += 1
                    if started >= 2:
                        both_started.set()
                if not stop_event.wait(timeout=5.0):
                    raise AssertionError("stop event was never set")
                raise PipelineCancelled("任务已停止")

            engine = HookedEngine(page_lines_for_book(), hook=per_engine_hook)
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
        self.assertEqual(len(created), 2)
        self.assertTrue(all(engine.closed for engine in created))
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

    def test_device_mismatch_warns_and_is_recorded_in_summary(self) -> None:
        events: list[tuple[str, str]] = []
        created: list[FakeOcrEngine] = []
        devices = itertools.cycle(["cuda", "cpu"])

        def factory(_cfg):
            engine = FakeOcrEngine(page_lines_for_book())
            engine.actual_device = next(devices)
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
        self.assertEqual(len(created), 2)
        self.assertTrue(
            any(
                level == "WARN" and "OCR 进程设备不一致" in message
                for message, level in events
            )
        )
        self.assertTrue(
            any(
                level == "WARN" and "实验性设置" in message
                for message, level in events
            )
        )
        summary = json.loads(
            (
                self.output_dir / "work" / "reports" / "run_summary.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(summary["ocr"]["devices"], ["cpu", "cuda"])
        self.assertEqual(summary["ocr"]["workers_used"], 2)

    def test_all_cpu_parallel_ocr_warns_about_contention(self) -> None:
        events: list[tuple[str, str]] = []

        def factory(_cfg):
            engine = FakeOcrEngine(page_lines_for_book())
            engine.actual_device = "cpu"
            return engine

        run_pipeline(
            self.input_dir,
            self.output_dir,
            self._config(2),
            parse_only=True,
            ocr_engine_factory=factory,
            log_callback=lambda message, level: events.append((message, level)),
        )
        self.assertTrue(
            any(
                level == "WARN" and "CPU 模式" in message
                for message, level in events
            )
        )

    def test_page_failure_warning_sanitizes_local_path(self) -> None:
        created: list[FakeOcrEngine] = []

        def factory(_cfg):
            def per_engine_hook(name: str) -> None:
                if name == "002.jpg":
                    raise RuntimeError(
                        f"cannot read image file '{self.input_dir / name}'"
                    )

            engine = HookedEngine(page_lines_for_book(), hook=per_engine_hook)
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

    def test_keyboard_interrupt_from_any_worker_is_not_swallowed(self) -> None:
        counter = itertools.count()
        counter_lock = threading.Lock()
        created: list[FakeOcrEngine] = []

        def factory(_cfg):
            with counter_lock:
                position = next(counter)
            if position == 0:
                engine = FakeOcrEngine(page_lines_for_book())
                created.append(engine)
                return engine
            raise KeyboardInterrupt("simulated interrupt")

        with self.assertRaises(KeyboardInterrupt):
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self._config(2),
                parse_only=True,
                ocr_engine_factory=factory,
            )
        self.assertTrue(created)
        self.assertTrue(created[0].closed)

    def test_cancellation_during_worker_startup_closes_siblings(self) -> None:
        counter = itertools.count()
        counter_lock = threading.Lock()
        created: list[FakeOcrEngine] = []

        def factory(_cfg):
            with counter_lock:
                position = next(counter)
            if position == 0:
                engine = FakeOcrEngine(page_lines_for_book())
                created.append(engine)
                return engine
            raise PipelineCancelled("任务已停止")

        with self.assertRaises(PipelineCancelled):
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self._config(2),
                parse_only=True,
                ocr_engine_factory=factory,
            )
        self.assertTrue(created)
        self.assertTrue(created[0].closed)

    def test_cancellation_keeps_completed_page_and_leaves_inflight_pending(self) -> None:
        stop_event = threading.Event()
        started_003 = threading.Event()
        created: list[FakeOcrEngine] = []

        def factory(_cfg):
            def per_engine_hook(name: str) -> None:
                if name == "003.jpg":
                    started_003.set()
                    if not stop_event.wait(timeout=5.0):
                        raise AssertionError("stop event was never set")
                    raise PipelineCancelled("任务已停止")

            engine = HookedEngine(page_lines_for_book(), hook=per_engine_hook)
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
        self.assertTrue(all(engine.closed for engine in created))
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
