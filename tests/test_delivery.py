from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from novel_translator.config import (
    resolve_config_path,
    resolve_model_cache_dir,
)
from scripts.check_release import run_checks

ROOT = Path(__file__).resolve().parent.parent
HAS_UV = importlib.util.find_spec("uv") is not None


class DeliveryTests(unittest.TestCase):
    def test_writable_data_dir_environment_changes_default_config_and_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            with mock.patch.dict(
                os.environ,
                {
                    "NOVEL_TRANSLATOR_DATA_DIR": str(data),
                    "NOVEL_TRANSLATOR_CONFIG": "",
                    "NOVEL_TRANSLATOR_MODEL_CACHE": "",
                },
            ):
                self.assertEqual(resolve_config_path(), data / "config.json")
                self.assertEqual(resolve_model_cache_dir(""), data / ".cache")
                self.assertEqual(resolve_model_cache_dir("custom/models"), data / "custom/models")
            with mock.patch.dict(
                os.environ,
                {"NOVEL_TRANSLATOR_MODEL_CACHE": str(Path(tmp) / "env_models")},
            ):
                self.assertEqual(resolve_model_cache_dir("ignored"), Path(tmp) / "env_models")

    def test_launchers_discover_instead_of_requiring_one_local_path(self) -> None:
        gui = (ROOT / "run_gui.bat").read_text(encoding="utf-8", errors="replace")
        cli = (ROOT / "run_cli.bat").read_text(encoding="utf-8", errors="replace")
        self.assertIn("GODOT_EXE", gui)
        self.assertIn("tools\\godot", gui)
        self.assertIn("where Godot_v4.7.2-stable_win64.exe", gui)
        self.assertIn("NOVEL_TRANSLATOR_PYTHON", cli)
        self.assertIn(".venv", cli)
        self.assertIn("scripts\\setup_env.ps1", cli)

        project = (ROOT / "godot_gui" / "project.godot").read_text(encoding="utf-8")
        self.assertIn('python=""', project)
        self.assertNotIn("C:/Users/", project)
        launcher = (ROOT / "godot_gui/scripts/autoload/backend_launcher.gd").read_text(
            encoding="utf-8"
        )
        for token in (
            "NOVEL_TRANSLATOR_PYTHON",
            "_first_python_candidate",
            "CONDA_PREFIX",
            ".venv/Scripts/python.exe",
            "NOVEL_TRANSLATOR_PYTHON",
        ):
            self.assertIn(token, launcher)
        app = (ROOT / "godot_gui/scripts/app.gd").read_text(encoding="utf-8")
        self.assertIn("REQUIRED_GODOT_MINOR := 7", app)
        self.assertIn("_check_godot_version", app)

    def test_batch_launchers_are_ascii_with_crlf_for_cmd_exe(self) -> None:
        # cmd.exe on a non-UTF-8 Windows code page mis-parses UTF-8/LF batch
        # files (the original GUI failure). Keep batch files plain ASCII+CRLF.
        for name in ("run_gui.bat", "run_cli.bat"):
            with self.subTest(name=name):
                data = (ROOT / name).read_bytes()
                data.decode("ascii")
                self.assertEqual(data.count(b"\r\n"), data.count(b"\n"))
                self.assertNotIn(b"\r", data.replace(b"\r\n", b""))

    def test_single_version_source_and_release_artifacts(self) -> None:
        version = (ROOT / "version").read_text(encoding="utf-8").strip()
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        self.assertIn(f"## {version}", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
        self.assertTrue((ROOT / "LICENSE").is_file())
        self.assertIn("GNU GENERAL PUBLIC LICENSE", (ROOT / "LICENSE").read_text(encoding="utf-8"))
        self.assertTrue((ROOT / "COPYRIGHT.md").is_file())
        self.assertTrue((ROOT / "THIRD_PARTY_NOTICES.md").is_file())
        self.assertTrue((ROOT / "DEVELOPMENT.md").is_file())
        self.assertTrue((ROOT / "uv.lock").is_file())
        self.assertFalse((ROOT / ".github" / "workflows").exists())

    @unittest.skipUnless(HAS_UV, "uv is required for the lock freshness check")
    def test_release_check_passes_with_fresh_lockfile(self) -> None:
        result = run_checks(check_lock=True)
        failed = [item for item in result["checks"] if not item["ok"]]
        self.assertTrue(result["ok"], failed)


if __name__ == "__main__":
    unittest.main()
