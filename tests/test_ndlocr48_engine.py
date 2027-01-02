from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from novel_translator.config import AppConfig
from novel_translator.ndlocr48_engine import (
    NDLOCR48OcrEngine,
    NDLOCR48WorkerError,
    default_ndlocr48_venv,
    lines_from_ndlocr_json,
    normalize_ocr48_device,
    resolve_ndlocr48_python,
)
from novel_translator.ndlocr48_setup import ocr48_status
from novel_translator.ocr48_runtime import decode_tokens

ROOT = Path(__file__).resolve().parent.parent


class NDLOCR48HelperTests(unittest.TestCase):
    def test_lines_from_json_keeps_text_geometry_and_confidence(self) -> None:
        lines = lines_from_ndlocr_json(
            [
                {
                    "boundingBox": [[10, 20], [10, 80], [38, 20], [38, 80]],
                    "text": "「テスト」",
                    "isTextline": "true",
                    "confidence": 0.94,
                },
                {
                    "boundingBox": [[0, 0], [0, 1], [1, 0], [1, 1]],
                    "text": "ルビ",
                    "isTextline": "false",
                    "confidence": 0.5,
                },
                {
                    "boundingBox": [[900, 198], [900, 220], [911, 198], [911, 220]],
                    "text": "5",
                    "isTextline": "true",
                    "confidence": 0.3,
                },
                {"boundingBox": [], "text": "  ", "isTextline": "true"},
                {
                    "boundingBox": [[50, 20], [78, 20], [78, 80], [50, 80]],
                    "text": "二行目",
                    "isTextline": "true",
                    "confidence": 0.9,
                },
            ]
        )
        self.assertEqual(len(lines), 2)
        line = lines[0]
        self.assertEqual(line.text, "「テスト」")
        self.assertAlmostEqual(line.score or 0.0, 0.94)
        self.assertEqual(line.bounds, (10.0, 20.0, 38.0, 80.0))
        self.assertEqual(line.source_index, 0)
        # The source index is the position in the backend's line output, so
        # skipped non-text lines leave gaps instead of being renumbered.
        self.assertEqual(lines[1].source_index, 4)

    def test_decode_tokens_skips_start_and_breaks_at_end(self) -> None:
        model = type(
            "FakeModel",
            (),
            {"dictionary": ["<PAD>", "<S>", "舞", "<SP>", "台", "</S>", "X"]},
        )()
        text, score = decode_tokens(model, np.array([1, 2, 3, 4, 5, 6]), 0.75)
        self.assertEqual(text, "舞 台")
        self.assertAlmostEqual(score, 0.75)

    def test_crop_line_image_pads_and_rotates_vertical_text(self) -> None:
        try:
            import cv2  # noqa: F401
        except ImportError:  # pragma: no cover - optional in the main env
            self.skipTest("OpenCV is not installed in the main test environment")
        from novel_translator.ocr48_runtime import crop_line_image

        region = np.zeros((100, 20, 3), dtype=np.uint8)
        rotated = crop_line_image(region, pad=2)
        self.assertEqual(rotated.shape, (24, 104, 3))
        self.assertTrue(np.all(rotated[:2] == 255))

    def test_device_normalization(self) -> None:
        self.assertEqual(normalize_ocr48_device(" CUDA "), "cuda")
        self.assertEqual(normalize_ocr48_device("auto"), "auto")
        self.assertEqual(normalize_ocr48_device("other"), "auto")

    def test_resolve_python_and_env_override(self) -> None:
        self.assertTrue(str(default_ndlocr48_venv()).endswith("ndlocr48-venv"))
        with tempfile.TemporaryDirectory() as tmp:
            explicit = Path(tmp) / "python.exe"
            explicit.write_text("", encoding="utf-8")
            self.assertEqual(resolve_ndlocr48_python(str(explicit)), explicit)
            env_python = Path(tmp) / "env-python.exe"
            env_python.write_text("", encoding="utf-8")
            with mock.patch.dict(
                os.environ,
                {"NOVEL_TRANSLATOR_NDLOCR48_PYTHON": str(env_python)},
            ):
                self.assertEqual(resolve_ndlocr48_python(""), env_python)

    def test_installer_auto_device_falls_back_for_old_or_missing_cuda(self) -> None:
        path = ROOT / "scripts" / "install_ndlocr48.py"
        spec = importlib.util.spec_from_file_location("_test_install_ocr48", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with mock.patch.object(module, "_driver_cuda_version", return_value=(12, 6)):
            self.assertEqual(module._choose_device("auto"), "cuda")
        with mock.patch.object(module, "_driver_cuda_version", return_value=(12, 4)):
            self.assertEqual(module._choose_device("auto"), "cpu")
        with mock.patch.object(module, "_driver_cuda_version", return_value=None):
            self.assertEqual(module._choose_device("auto"), "cpu")
        self.assertEqual(module._choose_device("cpu"), "cpu")

    def test_installer_creates_ocr_venv_from_persistent_base_python(self) -> None:
        path = ROOT / "scripts" / "install_ndlocr48.py"
        spec = importlib.util.spec_from_file_location("_test_install_ocr48_base", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base-python.exe"
            base.write_text("", encoding="utf-8")
            venv_python = Path(tmp) / "main-venv" / "Scripts" / "python.exe"
            venv_python.parent.mkdir(parents=True)
            venv_python.write_text("", encoding="utf-8")
            with (
                mock.patch.object(module.sys, "_base_executable", str(base)),
                mock.patch.object(module.sys, "executable", str(venv_python)),
            ):
                self.assertEqual(module._persistent_base_python(), base.resolve())

            ocr_venv = Path(tmp) / "ocr-venv"
            ocr_python = ocr_venv / "Scripts" / "python.exe"
            commands: list[list[str]] = []
            with (
                mock.patch.object(
                    module, "_persistent_base_python", return_value=base.resolve()
                ),
                mock.patch.object(module, "_run", side_effect=commands.append),
            ):
                module._install_python(ocr_venv, ocr_python, "cpu", "")
            self.assertEqual(commands[0], [str(base.resolve()), "-m", "venv", str(ocr_venv)])
            self.assertNotIn(str(venv_python), commands[0])


class NDLOCR48SetupTests(unittest.TestCase):
    def test_status_reports_all_files_missing_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg = AppConfig()
            cfg.ocr.ndlocr48_python = str(base / "missing-python.exe")
            with (
                mock.patch(
                    "novel_translator.ndlocr48_setup.resolve_ndlocr48_python",
                    return_value=None,
                ),
                mock.patch(
                    "novel_translator.ndlocr48_setup.default_ocr48_model_dir",
                    return_value=base / "models",
                ),
                mock.patch(
                    "novel_translator.ndlocr48_setup.default_ocr48_upstream_dir",
                    return_value=base / "upstream",
                ),
                mock.patch(
                    "novel_translator.ndlocr48_setup.ndlocr_model_cache_dir",
                    return_value=base / "detector",
                ),
            ):
                status = ocr48_status(cfg)
            self.assertEqual(status["backend"], "ndlocr48")
            self.assertEqual(status["label"], "NDLOCR-Lite 检测 + 48px 识别")
            self.assertEqual(len(status["models"]), 5)
            self.assertFalse(status["ready"])
            self.assertFalse(status["venv_ready"])
            self.assertTrue(all(item["state"] == "missing" for item in status["models"]))
            self.assertEqual(status["device"], "auto")

    def test_status_ready_when_venv_and_all_files_are_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            python = base / "python.exe"
            python.write_text("", encoding="utf-8")
            models = base / "models"
            upstream = base / "upstream"
            detector = base / "detector"
            for folder in (models, upstream, detector):
                folder.mkdir()
            for filename in (
                "ocr_ar_48px.ckpt",
                "alphabet-all-v7.txt",
            ):
                (models / filename).write_bytes(b"x")
            for filename in ("model_48px.py", "xpos_relative_position.py"):
                (upstream / filename).write_bytes(b"x")
            (detector / "deim-s-1024x1024-261124.onnx").write_bytes(b"x")
            cfg = AppConfig()
            with (
                mock.patch(
                    "novel_translator.ndlocr48_setup.resolve_ndlocr48_python",
                    return_value=python,
                ),
                mock.patch(
                    "novel_translator.ndlocr48_setup.default_ocr48_model_dir",
                    return_value=models,
                ),
                mock.patch(
                    "novel_translator.ndlocr48_setup.default_ocr48_upstream_dir",
                    return_value=upstream,
                ),
                mock.patch(
                    "novel_translator.ndlocr48_setup.ndlocr_model_cache_dir",
                    return_value=detector,
                ),
                mock.patch(
                    "novel_translator.ndlocr48_setup.verify_file",
                    return_value=True,
                ),
                mock.patch(
                    "novel_translator.ndlocr48_setup.DETECTOR_EXPECTED_SIZE",
                    1,
                ),
            ):
                status = ocr48_status(cfg)
            self.assertTrue(status["ready"])
            self.assertTrue(all(item["state"] == "ready" for item in status["models"]))


class NDLOCR48EngineProtocolTests(unittest.TestCase):
    def test_engine_runs_worker_with_auto_device_protocol(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            worker = Path(tmp) / "worker.py"
            worker.write_text(
                "\n".join(
                    [
                        "import json, sys",
                        "assert sys.argv[sys.argv.index('--device') + 1] == 'auto'",
                        "print(json.dumps({'ready': True, 'device': 'cpu'}), flush=True)",
                        "for raw in sys.stdin:",
                        "    req = json.loads(raw)",
                        "    if req.get('cmd') == 'quit':",
                        "        break",
                        "    print(json.dumps({'id': req['id'], 'ok': True, 'lines': [",
                        "        {'boundingBox': [[0, 0], [0, 20], [10, 0], [10, 20]],",
                        "         'text': '「テスト」', 'isTextline': 'true',",
                        "         'confidence': 0.9}",
                        "    ]}, ensure_ascii=False), flush=True)",
                    ]
                ),
                encoding="utf-8",
            )
            image = Path(tmp) / "page.png"
            image.write_bytes(b"not an image; the fake worker does not read it")
            engine = NDLOCR48OcrEngine(
                python_executable=Path(sys.executable),
                worker_path=worker,
                timeout_seconds=10,
                ready_timeout_seconds=10,
            )
            try:
                lines = engine.recognize(image)
                self.assertEqual([line.text for line in lines], ["「テスト」"])
                self.assertEqual(engine.device, "auto")
                self.assertEqual(engine.actual_device, "cpu")
            finally:
                engine.close()
                engine.close()

    def test_concurrent_requests_are_correlated_and_may_finish_out_of_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            worker = Path(tmp) / "worker.py"
            worker.write_text(
                "\n".join(
                    [
                        "import json, sys",
                        "print(json.dumps({'ready': True, 'device': 'cpu'}), flush=True)",
                        "requests = [json.loads(sys.stdin.readline()) for _ in range(2)]",
                        "for req in reversed(requests):",
                        "    text = 'second' if req['path'].endswith('second.png') else 'first'",
                        "    print(json.dumps({'id': req['id'], 'ok': True, 'lines': [",
                        "        {'boundingBox': [[0, 0], [0, 20], [10, 0], [10, 20]],",
                        "         'text': text, 'isTextline': 'true',",
                        "         'confidence': 0.9}]}, ensure_ascii=False), flush=True)",
                        "for raw in sys.stdin:",
                        "    if json.loads(raw).get('cmd') == 'quit':",
                        "        break",
                    ]
                ),
                encoding="utf-8",
            )
            first = Path(tmp) / "first.png"
            second = Path(tmp) / "second.png"
            first.write_bytes(b"fake")
            second.write_bytes(b"fake")
            engine = NDLOCR48OcrEngine(
                python_executable=Path(sys.executable),
                worker_path=worker,
                timeout_seconds=10,
                ready_timeout_seconds=10,
            )
            results: dict[str, list[str]] = {}
            errors: list[BaseException] = []
            lock = threading.Lock()

            def call(name: str, path: Path) -> None:
                try:
                    lines = engine.recognize(path)
                    with lock:
                        results[name] = [line.text for line in lines]
                except BaseException as exc:  # noqa: BLE001
                    with lock:
                        errors.append(exc)

            try:
                threads = [
                    threading.Thread(target=call, args=("first", first)),
                    threading.Thread(target=call, args=("second", second)),
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=5.0)
                self.assertFalse(any(thread.is_alive() for thread in threads))
                self.assertEqual(errors, [])
                self.assertEqual(results, {"first": ["first"], "second": ["second"]})
            finally:
                engine.close()

    def test_worker_exit_is_classified_as_fatal_engine_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            worker = Path(tmp) / "worker.py"
            worker.write_text(
                "\n".join(
                    [
                        "import json, sys",
                        "print(json.dumps({'ready': True, 'device': 'cpu'}), flush=True)",
                        "raw = sys.stdin.readline()",
                        "sys.exit(7)",
                    ]
                ),
                encoding="utf-8",
            )
            image = Path(tmp) / "page.png"
            image.write_bytes(b"not an image; the fake worker does not read it")
            engine = NDLOCR48OcrEngine(
                python_executable=Path(sys.executable),
                worker_path=worker,
                timeout_seconds=10,
                ready_timeout_seconds=10,
            )
            try:
                with self.assertRaises(NDLOCR48WorkerError) as context:
                    engine.recognize(image)
                self.assertTrue(context.exception.engine_fatal)
                self.assertIn("工作进程", str(context.exception))
            finally:
                engine.close()

    def test_engine_error_points_to_combined_installer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            worker = Path(tmp) / "worker.py"
            worker.write_text(
                "import json, sys\n"
                "print(json.dumps({'ready': False, 'error': 'missing torch'}), flush=True)\n"
                "sys.exit(1)\n",
                encoding="utf-8",
            )
            with self.assertRaises(Exception) as context:
                NDLOCR48OcrEngine(
                    python_executable=Path(sys.executable),
                    worker_path=worker,
                    timeout_seconds=10,
                    ready_timeout_seconds=10,
                )
            self.assertIn("missing torch", str(context.exception))
            self.assertIn("scripts/install_ndlocr48.py", str(context.exception))


if __name__ == "__main__":
    unittest.main()
