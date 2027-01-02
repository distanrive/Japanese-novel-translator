"""Read-only release checks for Japanese Novel Translator.

Use ``python scripts/check_release.py`` before tagging a release.  The script
never modifies files and never calls an external API; the optional lockfile
freshness check only runs the local ``uv lock --check``.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


REQUIRED_FILES = (
    "README.md",
    "DEVELOPMENT.md",
    "LICENSE",
    "COPYRIGHT.md",
    "THIRD_PARTY_NOTICES.md",
    "CHANGELOG.md",
    "pyproject.toml",
    "uv.lock",
    "requirements.txt",
    "requirements-dev.txt",
    "godot_gui/project.godot",
    "godot_gui/THIRD_PARTY_NOTICES.md",
    "novel_translator/prompts/ja_zh.json",
    "novel_translator/prompts/glossary_extraction_zh.json",
    "novel_translator/prompts/glossary_generation_zh.json",
    "novel_translator/translation_benchmark.py",
    "scripts/translation_benchmark.py",
    "examples/character-notes.template.md",
    "examples/translation_benchmark.example.json",
)

FORBIDDEN_LOCAL_MARKERS = (
    "C:/Users/",
    "C:\\Users\\",
)

SHIPPING_PATHS = (
    "run_gui.bat",
    "run_cli.bat",
    "godot_gui/project.godot",
    "godot_gui/backend/main.py",
    "godot_gui/scripts",
    "novel_translator",
    "scripts/install_ndlocr48.py",
    "scripts/setup_env.ps1",
)


def _check(checks: list[dict], name: str, ok: bool, detail: str = "") -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})


def _iter_shipping_files() -> list[Path]:
    files: list[Path] = []
    for name in SHIPPING_PATHS:
        path = ROOT / name
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files.extend(
                item
                for item in path.rglob("*")
                if item.is_file()
                and item.suffix.lower() in {".py", ".gd", ".ps1", ".json", ".bat"}
                and "__pycache__" not in item.parts
                and "prompts" not in item.parts
            )
    return sorted(set(files))


def run_checks(*, check_lock: bool = True) -> dict:
    checks: list[dict] = []
    for name in REQUIRED_FILES:
        _check(checks, f"required:{name}", (ROOT / name).is_file())

    version = (ROOT / "version").read_text(encoding="utf-8").strip() if (ROOT / "version").is_file() else ""
    _check(
        checks,
        "version:semver",
        bool(re.fullmatch(r"\d+\.\d+\.\d+", version)),
        version,
    )
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8") if (ROOT / "CHANGELOG.md").is_file() else ""
    _check(
        checks,
        "changelog:current-version",
        bool(version) and f"## {version}" in changelog,
        f"## {version}",
    )

    try:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8")).get("project", {})
    except (OSError, tomllib.TOMLDecodeError) as exc:
        project = {}
        _check(checks, "pyproject:parse", False, str(exc))
    else:
        dynamic = project.get("dynamic") or []
        _check(
            checks,
            "version:single-source",
            "version" in dynamic and "version" not in project,
            "pyproject version must be dynamic from ./version",
        )
        _check(
            checks,
            "license:gpl-3-or-later",
            str((project.get("license") or {}).get("text", "")).startswith("GPL-3.0-or-later"),
        )

    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8", errors="replace") if (ROOT / "LICENSE").is_file() else ""
    _check(
        checks,
        "license:gpl-text",
        "GNU GENERAL PUBLIC LICENSE" in license_text and "Version 3" in license_text,
    )

    leaked: list[str] = []
    for path in _iter_shipping_files():
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for marker in FORBIDDEN_LOCAL_MARKERS:
            if marker in text:
                leaked.append(f"{path.relative_to(ROOT)}: {marker}")
    _check(
        checks,
        "paths:no-developer-specific-absolute-path",
        not leaked,
        "; ".join(leaked),
    )

    example_path = ROOT / "assets/config.example.json"
    try:
        example = json.loads(example_path.read_text(encoding="utf-8"))
        example_api = example.get("api", {})
        key_free = (
            not str(example_api.get("api_key_encrypted", "")).strip()
            and not any(str(value).strip() for value in (example_api.get("api_keys_encrypted") or {}).values())
        )
    except (OSError, ValueError, AttributeError):
        key_free = False
    _check(checks, "config-example:no-keys", key_free)

    if check_lock:
        try:
            result = subprocess.run(
                [sys.executable, "-m", "uv", "lock", "--check"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            _check(
                checks,
                "uv.lock:fresh",
                result.returncode == 0,
                (result.stderr or result.stdout or "").strip()[-500:],
            )
        except (OSError, subprocess.SubprocessError) as exc:
            _check(checks, "uv.lock:fresh", False, f"无法运行 uv lock --check：{exc}")

    passed = all(item["ok"] for item in checks)
    return {"ok": passed, "version": version, "checks": checks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Japanese Novel Translator release checks")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--skip-lock-check", action="store_true")
    args = parser.parse_args(argv)
    result = run_checks(check_lock=not args.skip_lock_check)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for item in result["checks"]:
            mark = "PASS" if item["ok"] else "FAIL"
            detail = f" — {item['detail']}" if item["detail"] and not item["ok"] else ""
            print(f"[{mark}] {item['name']}{detail}")
        print("发布检查通过。" if result["ok"] else "发布检查未通过，请修复上面的 FAIL 项。")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
