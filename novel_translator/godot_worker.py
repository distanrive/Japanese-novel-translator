"""Worker entry point launched by the Godot WebSocket backend.

Pipeline logs and progress are emitted as one-line JSON events on stdout using
``EVENT_PREFIX``. Human-readable library output stays on stderr, which the
backend drains separately. When launched by the backend, a parent-PID watchdog
exits the worker if the backend disappears so no GPU-heavy orphan remains.

The watchdog deliberately does NOT read stdin: a background ``sys.stdin``
reader holds the buffered-reader lock, which can deadlock native OCR libraries
during model initialization. Polling the parent process handle avoids that
interaction.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from novel_translator.config import load_config  # noqa: E402
from novel_translator.godot_events import (  # noqa: E402
    EVENT_OCR_ORGANIZED,
    EVENT_PREFIX,
)
from novel_translator.pipeline import (  # noqa: E402
    append_fatal_error_log,
    run_pipeline,
    sanitize_error_text,
)


def _emit(payload: dict) -> None:
    try:
        print(EVENT_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)
    except (BrokenPipeError, OSError, ValueError):
        pass


def _emit_log(message: str, level: str = "INFO") -> None:
    _emit({"kind": "log", "level": level, "message": message})


def _emit_progress(phase: str, current: int, total: int, message: str) -> None:
    _emit(
        {
            "kind": "progress",
            "phase": phase,
            "current": int(current),
            "total": int(total),
            "message": message,
        }
    )


def _emit_ocr_organized() -> None:
    _emit({"kind": EVENT_OCR_ORGANIZED})


def _start_parent_watchdog() -> None:
    """Exit if the backend parent process disappears."""

    if os.name != "nt" or os.environ.get("JNT_PARENT_GUARD") != "1":
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        process_query_limited_information = 0x1000
        still_active = 259
        handle = kernel32.OpenProcess(
            process_query_limited_information, False, os.getppid()
        )
        if not handle:
            return
    except Exception:
        return

    def watch() -> None:
        try:
            while True:
                exit_code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    break
                if exit_code.value != still_active:
                    os._exit(1)
                time.sleep(1.0)
        except Exception:
            pass
        finally:
            try:
                kernel32.CloseHandle(handle)
            except Exception:
                pass

    threading.Thread(target=watch, name="jnt-parent-watchdog", daemon=True).start()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Godot GUI pipeline worker")
    parser.add_argument("--config", required=True, help="config.json path")
    parser.add_argument("--input", required=True, help="image folder")
    parser.add_argument("--output", required=True, help="output folder")
    parser.add_argument("--parse-only", action="store_true")
    parser.add_argument("--force-ocr", action="store_true")
    parser.add_argument("--continue-on-page-error", action="store_true")
    parser.add_argument("--reuse-ocr", action="store_true")
    parser.add_argument("--translate-only", action="store_true")
    parser.add_argument("--export-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, OSError, ValueError):
            pass
    _start_parent_watchdog()
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
        result = run_pipeline(
            Path(args.input),
            Path(args.output),
            config,
            parse_only=args.parse_only,
            force_ocr=args.force_ocr,
            continue_on_page_error=args.continue_on_page_error,
            reuse_ocr=args.reuse_ocr,
            translate_only=args.translate_only,
            export_only=args.export_only,
            log_callback=_emit_log,
            progress_callback=_emit_progress,
            ocr_organized_callback=_emit_ocr_organized,
        )
    except Exception as exc:  # noqa: BLE001 - report a readable failure to the GUI
        traceback.print_exc(file=sys.stderr)
        message = str(exc).strip() or type(exc).__name__
        append_fatal_error_log(
            args.output, exc, input_dir=args.input
        )
        _emit(
            {
                "kind": "error",
                "message": sanitize_error_text(
                    message, (args.input, args.output)
                ),
            }
        )
        return 1
    _emit(
        {
            "kind": "result",
            "ok": True,
            "input_dir": str(result.input_dir),
            "output_dir": str(result.output_dir),
            "jp_markdown": str(result.jp_markdown),
            "zh_markdown": str(result.zh_markdown) if result.zh_markdown else "",
            "warnings": list(result.warnings),
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
