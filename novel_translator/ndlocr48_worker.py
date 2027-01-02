"""Standalone worker: NDLOCR-Lite detection/layout + 48px line recognition.

Run inside the managed ``.cache/ndlocr48-venv`` environment.  The detector
and reading-order implementation still come from NDLOCR-Lite; only the line
recognizer is replaced by the 48px AR model from the pinned upstream
manga-image-translator checkout.  stdout is reserved for JSON-lines protocol
messages.

One worker loads exactly one detector and one 48px model.  Detection/layout
runs in one thread and recognition in another so the parent may send two
pages concurrently: page N can be recognized on the GPU while page N+1 is
still being detected on the CPU.  Recognition itself remains serial and the
model, CUDA context and allocator cache are shared by every request.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import threading
import traceback
from pathlib import Path


def _prepare_import_path() -> Path:
    script_dir = Path(__file__).resolve().parent
    project_root = script_dir.parent
    # Never let novel_translator/secrets.py shadow the stdlib secrets module.
    sys.path[:] = [
        entry
        for entry in sys.path
        if Path(entry or os.getcwd()).resolve() != script_dir
    ]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    return project_root


def _load_engine(args: argparse.Namespace):
    import numpy as np  # type: ignore
    from PIL import Image  # type: ignore
    import ocr  # type: ignore  # top-level module from ndlocr-lite
    import model_download  # type: ignore
    import torch  # type: ignore
    from novel_translator import ocr48_runtime

    base_dir = Path(ocr.__file__).resolve().parent
    # Detection runs on ONNX Runtime CPU; the 48px recognizer may use CUDA
    # PyTorch when available.  Keeping the detector on CPU avoids requiring
    # onnxruntime-gpu and its CUDA-version lock.
    detector_name, detector_hash = model_download.MODELS["det_weights"]
    detector_path = model_download.get_model_path(
        detector_name, detector_hash, base_dir / "model"
    )
    detector_args = argparse.Namespace(
        det_weights=str(detector_path),
        det_classes=str(base_dir / "config" / "ndl.yaml"),
        det_score_threshold=0.2,
        det_conf_threshold=0.25,
        det_iou_threshold=0.2,
        det_overlap_threshold=0.9,
        device="cpu",
        enable_tcy=False,
    )
    detector = ocr.get_detector(detector_args)
    selected_device = ocr48_runtime.resolve_device(args.device)
    recognizer = ocr48_runtime.load_model(
        Path(args.model_dir), Path(args.upstream_dir), selected_device
    )
    return (
        np,
        Image,
        ocr,
        detector,
        recognizer,
        selected_device,
        str(torch.__version__),
    )


def main() -> int:
    project_root = _prepare_import_path()
    from novel_translator import ocr48_runtime

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--device", choices=["auto", "cpu", "cuda"], default="auto"
    )
    parser.add_argument(
        "--model-dir",
        default=os.environ.get(
            "NOVEL_TRANSLATOR_OCR48_MODEL_DIR",
            str(project_root / ".cache" / "ocr48-models"),
        ),
    )
    parser.add_argument(
        "--upstream-dir",
        default=os.environ.get(
            "NOVEL_TRANSLATOR_OCR48_UPSTREAM_DIR",
            str(project_root / ".cache" / "ocr48-upstream"),
        ),
    )
    args = parser.parse_args()

    # Keep a private protocol channel; NDLOCR and ONNX may print to stdout.
    protocol = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    send_lock = threading.Lock()

    def send(payload: dict) -> None:
        try:
            with send_lock:
                protocol.write(json.dumps(payload, ensure_ascii=False) + "\n")
                protocol.flush()
        except (OSError, ValueError):
            pass

    try:
        (
            np,
            Image,
            ocr,
            detector,
            recognizer,
            selected_device,
            torch_version,
        ) = _load_engine(args)
        # Detection, XML line geometry and reading order still come from
        # NDLOCR-Lite.  Skip its recognizer pass; the 48px pass below replaces
        # every line's text using the same detector boxes cropped from the
        # original page.
        ocr.process_cascade = (
            lambda alllineobj, *unused_args, **unused_kwargs: [
                "" for _ in alllineobj
            ]
        )
        send(
            {
                "ready": True,
                "device": selected_device,
                "torch": torch_version,
            }
        )
    except BaseException as exc:  # noqa: BLE001 - report initialization failures
        traceback.print_exc(file=sys.stderr)
        send({"ready": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1

    request_queue: queue.Queue[dict | None] = queue.Queue()
    recognition_queue: queue.Queue[dict | None] = queue.Queue(maxsize=2)
    shutdown = threading.Event()

    def detection_loop() -> None:
        while not shutdown.is_set():
            request = request_queue.get()
            if request is None or shutdown.is_set():
                break
            request_id = request.get("id")
            image_path = Path(str(request.get("path") or ""))
            try:
                with Image.open(image_path) as source:
                    image = np.array(source.convert("RGB"))
                result = ocr._run_ocr_on_image_array(
                    detector,
                    None,
                    None,
                    None,
                    image_path.name,
                    image,
                    "",
                    save_viz=False,
                )
                baseline_lines = result.get("json_lines") or []
                points_list = [
                    list(item.get("boundingBox") or []) for item in baseline_lines
                ]
                job = {
                    "id": request_id,
                    "image": image,
                    "baseline": baseline_lines,
                    "points": points_list,
                    "width": int(result.get("img_width") or image.shape[1]),
                    "height": int(result.get("img_height") or image.shape[0]),
                }
                while not shutdown.is_set():
                    try:
                        recognition_queue.put(job, timeout=0.25)
                        break
                    except queue.Full:
                        continue
            except BaseException as exc:  # noqa: BLE001 - page-local errors
                traceback.print_exc(file=sys.stderr)
                send(
                    {
                        "id": request_id,
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
        # The recognition thread may be waiting; always publish a sentinel.
        recognition_queue.put(None)

    def recognition_loop() -> None:
        while True:
            job = recognition_queue.get()
            if job is None:
                break
            if shutdown.is_set():
                continue
            request_id = job["id"]
            try:
                refined = ocr48_runtime.recognize_page_lines(
                    recognizer,
                    job["image"],
                    job["points"],
                    chunk_size=16,
                    pad=2,
                )
                baseline_lines = job["baseline"]
                for index, item in enumerate(baseline_lines):
                    if index < len(refined):
                        text = refined[index][0]
                        if text:
                            item["text"] = text
                send(
                    {
                        "id": request_id,
                        "ok": True,
                        "width": job["width"],
                        "height": job["height"],
                        "lines": baseline_lines,
                    }
                )
            except BaseException as exc:  # noqa: BLE001 - page-local errors
                traceback.print_exc(file=sys.stderr)
                send(
                    {
                        "id": request_id,
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )

    detection_thread = threading.Thread(
        target=detection_loop, name="ndlocr48-detect", daemon=True
    )
    recognition_thread = threading.Thread(
        target=recognition_loop, name="ndlocr48-recognize", daemon=True
    )
    detection_thread.start()
    recognition_thread.start()

    for raw in sys.stdin:
        if not raw.strip():
            continue
        request: dict = {}
        try:
            request = json.loads(raw)
            command = request.get("cmd")
            if command == "quit":
                break
            if command != "ocr":
                raise ValueError(f"未知命令：{command!r}")
            request_queue.put(request)
        except BaseException as exc:  # noqa: BLE001 - page-local protocol errors
            traceback.print_exc(file=sys.stderr)
            send(
                {
                    "id": request.get("id") if isinstance(request, dict) else None,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    # Normal completion has no pending requests.  On cancellation/error the
    # engine closes this process; dropping queued pages avoids starting new
    # GPU work after the owner has already given up.
    shutdown.set()
    request_queue.put(None)
    detection_thread.join(timeout=10.0)
    recognition_thread.join(timeout=10.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
