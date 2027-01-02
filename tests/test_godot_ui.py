from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GODOT_DIR = ROOT / "godot_gui"

_GODOT_CANDIDATES = [
    os.environ.get("GODOT_CONSOLE_EXE", ""),
    os.environ.get("GODOT_EXE", ""),
    r"D:\Program Files\Godot_v4.7.2-stable_win64\Godot_v4.7.2-stable_win64_console.exe",
    r"D:\Program Files\Godot_v4.7.2-stable_win64\Godot_v4.7.2-stable_win64.exe",
]
GODOT_EXE = next(
    (Path(path) for path in _GODOT_CANDIDATES if path and Path(path).is_file()),
    None,
)


class GodotHeadlessSmokeTests(unittest.TestCase):
    @unittest.skipUnless(GODOT_EXE is not None, "Godot 4.7 executable is not installed")
    def test_project_starts_headlessly_without_script_errors(self) -> None:
        assert GODOT_EXE is not None
        for page in ("work", "config", "about"):
            with self.subTest(page=page):
                result = subprocess.run(
                    [
                        str(GODOT_EXE),
                        "--headless",
                        "--path",
                        str(GODOT_DIR),
                        "--quit-after",
                        "30",
                        "--",
                        "--no-backend-autostart",
                        f"--only={page}",
                    ],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=90,
                )
                output = (result.stdout or "") + (result.stderr or "")
                self.assertEqual(result.returncode, 0, output[-4000:])
                self.assertNotIn("SCRIPT ERROR", output)
                self.assertNotIn("Parse Error", output)
                self.assertNotIn("Failed to load script", output)

    @unittest.skipUnless(GODOT_EXE is not None, "Godot 4.7 executable is not installed")
    def test_config_page_layout_fits_at_wide_and_minimum_sizes(self) -> None:
        """The config form must stay aligned and inside the window while resizing."""

        assert GODOT_EXE is not None
        probe = ROOT / "tests" / "godot_config_layout_probe.gd"
        with tempfile.TemporaryDirectory(prefix="jnt_godot_config_layout_") as appdata:
            env = os.environ.copy()
            env["APPDATA"] = appdata
            result = subprocess.run(
                [
                    str(GODOT_EXE),
                    "--headless",
                    "--path",
                    str(GODOT_DIR),
                    "--script",
                    str(probe),
                    "--",
                    "--no-backend-autostart",
                    "--reset-window",
                    "--ui-scale=1.25",
                ],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
        output = (result.stdout or "") + (result.stderr or "")
        self.assertEqual(result.returncode, 0, output[-6000:])
        self.assertIn("[config-layout] PASS", output)
        self.assertNotIn("SCRIPT ERROR", output)
        self.assertNotIn("Parse Error", output)
        self.assertNotIn("[config-layout] FAIL", output)

    @unittest.skipUnless(GODOT_EXE is not None, "Godot 4.7 executable is not installed")
    def test_config_page_layout_adapts_at_150_percent_ui_scale(self) -> None:
        """Changing UI scale must reflow/retain compact columns without overflow."""

        assert GODOT_EXE is not None
        probe = ROOT / "tests" / "godot_config_layout_probe.gd"
        with tempfile.TemporaryDirectory(prefix="jnt_godot_config_layout_150_") as appdata:
            env = os.environ.copy()
            env["APPDATA"] = appdata
            result = subprocess.run(
                [
                    str(GODOT_EXE),
                    "--headless",
                    "--path",
                    str(GODOT_DIR),
                    "--script",
                    str(probe),
                    "--",
                    "--no-backend-autostart",
                    "--reset-window",
                    "--ui-scale=1.5",
                ],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
        output = (result.stdout or "") + (result.stderr or "")
        self.assertEqual(result.returncode, 0, output[-6000:])
        self.assertIn("[config-layout] PASS", output)
        self.assertNotIn("SCRIPT ERROR", output)
        self.assertNotIn("Parse Error", output)
        self.assertNotIn("[config-layout] FAIL", output)

    @unittest.skipUnless(GODOT_EXE is not None, "Godot 4.7 executable is not installed")
    def test_pages_share_widths_button_grid_and_ocr_environment_ui(self) -> None:
        """All pages use PageFrame; buttons are 12-column responsive; OCR UI moved."""

        assert GODOT_EXE is not None
        probe = ROOT / "tests" / "godot_gui_pages_probe.gd"
        with tempfile.TemporaryDirectory(prefix="jnt_godot_pages_") as appdata:
            env = os.environ.copy()
            env["APPDATA"] = appdata
            result = subprocess.run(
                [
                    str(GODOT_EXE),
                    "--headless",
                    "--path",
                    str(GODOT_DIR),
                    "--script",
                    str(probe),
                    "--",
                    "--no-backend-autostart",
                    "--reset-window",
                    "--ui-scale=1.25",
                ],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
        output = (result.stdout or "") + (result.stderr or "")
        self.assertEqual(result.returncode, 0, output[-6000:])
        self.assertIn("[gui-pages] PASS", output)
        self.assertNotIn("SCRIPT ERROR", output)
        self.assertNotIn("Parse Error", output)
        self.assertNotIn("[gui-pages] FAIL", output)

    @unittest.skipUnless(GODOT_EXE is not None, "Godot 4.7 executable is not installed")
    def test_work_page_progress_resets_on_early_failure_and_cancel(self) -> None:
        """A queued job failure/cancel must not leave the previous 100% bar."""

        assert GODOT_EXE is not None
        probe = ROOT / "tests" / "godot_work_progress_probe.gd"
        with tempfile.TemporaryDirectory(prefix="jnt_godot_work_progress_") as appdata:
            env = os.environ.copy()
            env["APPDATA"] = appdata
            result = subprocess.run(
                [
                    str(GODOT_EXE),
                    "--headless",
                    "--path",
                    str(GODOT_DIR),
                    "--script",
                    str(probe),
                    "--",
                    "--no-backend-autostart",
                ],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
        output = (result.stdout or "") + (result.stderr or "")
        self.assertEqual(result.returncode, 0, output[-6000:])
        self.assertIn("[work-progress] PASS", output)
        self.assertNotIn("SCRIPT ERROR", output)
        self.assertNotIn("Parse Error", output)
        self.assertNotIn("[work-progress] FAIL", output)


if __name__ == "__main__":
    unittest.main()
