from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GODOT = ROOT / "godot_gui"

FORBIDDEN_TERMS = (
    "分章",
    "章节",
    "并行",
    "PySide6",
    "PyQt",
    "FILE_MODE_OPEN_FILE",
    "getOpenFileName",
)

COMMANDS = (
    "config_get",
    "config_set",
    "config_set_api_key",
    "config_clear_api_key",
    "config_restore",
    "config_recover",
    "job_start",
    "job_stop",
    "job_stop_all",
    "env_probe",
    "api_test_connection",
    "api_list_models",
    "model_status",
    "model_prepare",
)


def _frontend_text_files() -> list[Path]:
    files: list[Path] = []
    for suffix in ("*.gd", "*.py", "*.tscn", "*.godot", "*.md"):
        for path in GODOT.rglob(suffix):
            if ".godot" in path.parts:
                continue
            files.append(path)
    return sorted(files)


class GodotGuiContractTests(unittest.TestCase):
    def test_removed_features_and_pyside_are_gone(self) -> None:
        text = "\n".join(
            path.read_text(encoding="utf-8") for path in _frontend_text_files()
        )
        for term in FORBIDDEN_TERMS:
            self.assertNotIn(term, text)
        self.assertFalse((ROOT / "gui.py").exists())
        self.assertFalse((ROOT / "novel_translator" / "gui").exists())
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertNotIn("PySide6", requirements)
        self.assertIn("websockets", requirements)

    def test_work_page_only_accepts_folders(self) -> None:
        drop = (GODOT / "scripts" / "ui" / "folder_drop_zone.gd").read_text(
            encoding="utf-8"
        )
        self.assertIn("FileDialog.FILE_MODE_OPEN_DIR", drop)
        self.assertNotIn("FILE_MODE_OPEN_FILE", drop)
        scripts = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (GODOT / "scripts").rglob("*.gd")
        )
        self.assertNotIn("getOpenFileName", scripts)
        self.assertNotIn("FILE_MODE_OPEN_FILE", scripts)
        self.assertIn("folders_added", scripts)
        self.assertNotIn("files_added", scripts)

    def test_work_page_and_config_controls_are_present(self) -> None:
        work = (GODOT / "scripts" / "pages" / "work_page.gd").read_text(
            encoding="utf-8"
        )
        config = (GODOT / "scripts" / "pages" / "config_page.gd").read_text(
            encoding="utf-8"
        )
        about = (GODOT / "scripts" / "pages" / "about_page.gd").read_text(
            encoding="utf-8"
        )
        for label in (
            "全部开始",
            "全部停止",
            "失败页跳过并继续",
            "复用 OCR",
            "重新 OCR",
            "正常模式",
            "仅解析",
            "仅翻译",
            "仅导出",
            "清空日志",
            "打开目录",
            "阶段进度",
            "ProgressBar",
        ):
            self.assertIn(label, work)
        for label in (
            "保存密钥",
            "保存配置",
            "识别引擎",
            "NDLOCR-Lite 检测 + 48px 识别（本地，默认）",
            "术语表路径",
            "API 供应商",
            "API 协议",
            "测试连接",
            "获取模型",
            "文件名过滤词库",
            "封面词条",
            "插图词条",
            "目录词条",
            "版权词条",
            "空白/跳过词条",
            "恢复默认词库",
            "系列术语表",
            "自定义提示词",
            "翻译说明/语气表",
            "上下文段落数",
            "翻译并发数",
            "合并并发数",
            "总最大并发数",
            "OCR 流水线 lane 数",
            "保留日志份数",
            "提取术语候选（待审）",
            "自动生成术语表（解析后、翻译前）",
            "思考强度",
            "段落合并（可选）",
            "启用模型段落合并",
            "第二模型",
            "合并思考",
            "备份并恢复默认配置",
        ):
            self.assertIn(label, config)
        for label in ("准备 OCR 环境与模型", "刷新环境信息", "OCR 环境"):
            self.assertIn(label, config)
        self.assertIn("OcrEnvironmentFormat.summary", config)
        self.assertNotIn("ActionButton.new", about)
        self.assertNotIn("Button.new", about)
        self.assertNotIn("CMD_MODEL_PREPARE", about)
        self.assertNotIn("_model_request_id", about)
        self.assertIn("folders_added", (GODOT / "scripts" / "ui" / "folder_drop_zone.gd").read_text(encoding="utf-8"))
        self.assertIn("_stage_bars", work)
        self.assertNotIn("_progress_bar", work)
        self.assertIn("_table.item_selected.connect(_on_table_item_selected)", work)
        self.assertIn("_selected_path", work)
        self.assertIn("stage_state", work)
        self.assertIn('"filename_hints": {', config)
        self.assertIn('"filename_hints.blank": _hint_form_value(_hint_blank_edit)', config)
        self.assertIn("_default_hint_tokens", config)
        self.assertIn("_ocr_lanes_spin = _spin(1, 2, 1)", config)
        self.assertIn('"ocr.lanes": int(_ocr_lanes_spin.value)', config)
        self.assertIn('"lanes": int(_ocr_lanes_spin.value)', config)
        self.assertIn('"api.max_concurrency": int(_max_concurrency_spin.value)', config)
        self.assertIn('"max_concurrency": int(_max_concurrency_spin.value)', config)
        self.assertIn('"deepseek-v4-pro": 400', config)
        self.assertIn('"deepseek-flash": 2000', config)
        self.assertNotIn('"ocr.concurrency"', config)
        self.assertNotIn("API 地址", config)
        self.assertNotIn("var _base_url_edit", config)
        self.assertIsNone(
            re.search(r"(?<![A-Za-z0-9_])_base_url_edit(?![A-Za-z0-9_])", config)
        )
        self.assertIn('"base_url": _api_base_url', config)
        self.assertIn("FormGrid.new()", config)
        self.assertIn("_add_form_field(access_grid, \"API 供应商\"", config)
        self.assertIn("_add_form_field(access_grid, \"API 协议\"", config)
        self.assertIn("_models_button = ActionButton.new(\"获取模型\"", config)
        self.assertIn("_test_button = ActionButton.new(\"测试连接\"", config)
        self.assertIn("_key_actions_row = HBoxContainer.new()", config)
        self.assertIn("_ocr_actions_row = HBoxContainer.new()", config)
        self.assertIn("_add_form_field(key_grid, \"API Key\", _key_actions_row", config)
        self.assertIn("_key_actions_row.add_child(_key_save_button)", config)
        self.assertIn("_key_actions_row.add_child(_key_clear_button)", config)
        self.assertIn("_ocr_actions_row.add_child(_refresh_ocr_button)", config)
        self.assertIn("_ocr_actions_row.add_child(_prepare_ocr_button)", config)
        self.assertNotIn("_key_actions_grid", config)
        self.assertNotIn("_ocr_actions_grid", config)
        self.assertIn("_add_form_field(model_grid, \"思考强度\"", config)
        self.assertIn("_add_metric_field(params_grid, \"重试次数\"", config)
        self.assertIn("_add_metric_field(numeric_grid, \"上下文段落数\"", config)
        self.assertIn("_add_metric_field(numeric_grid, \"翻译并发数\"", config)
        self.assertLess(
            config.index('_add_metric_field(numeric_grid, "上下文段落数"'),
            config.index('_add_metric_field(numeric_grid, "翻译并发数"'),
        )
        self.assertIn("_dirty_label", config)
        self.assertIn("_wire_dirty_tracking()", config)
        self.assertIn("有未保存的修改", config)
        self.assertIn("check.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN", config)
        self.assertIn("_env_request_id = int(NetClient.send_command", config)
        self.assertIn("_model_request_id = int(NetClient.send_command", config)
        self.assertIn("_env_request_id = NetClient.send_command", about)
        self.assertIn("MSG_ENV_INFO", config)
        self.assertIn("CMD_MODEL_PREPARE", config)
        self.assertIn('int(msg.get("id", 0)) != _env_request_id', about)

    def test_godot_project_wiring(self) -> None:
        project = (GODOT / "project.godot").read_text(encoding="utf-8")
        self.assertIn('run/main_scene="res://scenes/app.tscn"', project)
        for name in ("ThemeManager", "NetClient", "AppShell", "BackendLauncher"):
            self.assertIn(f'{name}="*res://scripts/autoload/', project)
        self.assertIn('script="res://backend/main.py"', project)
        self.assertTrue((GODOT / "scenes" / "app.tscn").is_file())
        self.assertTrue((GODOT / "backend" / "main.py").is_file())
        self.assertTrue((GODOT / "scripts" / "pages" / "work_page.gd").is_file())
        self.assertTrue((GODOT / "scripts" / "pages" / "config_page.gd").is_file())
        self.assertTrue((GODOT / "scripts" / "pages" / "about_page.gd").is_file())
        app = (GODOT / "scripts" / "app.gd").read_text(encoding="utf-8")
        shell = (GODOT / "scripts" / "autoload" / "app_shell.gd").read_text(
            encoding="utf-8"
        )
        self.assertIn("恢复窗口大小", app)
        self.assertIn("window_restore_button", app)
        self.assertLess(
            app.index("恢复窗口大小"),
            app.index('scale_label.text = "界面缩放"'),
        )
        self.assertIn("AppShell.restore_window_size()", app)
        self.assertIn("func restore_window_size()", shell)
        self.assertIn("func get_default_window_size()", shell)
        self.assertIn("display/window/size/viewport_width", shell)

    def test_frontend_backend_command_names_match(self) -> None:
        proto = (GODOT / "scripts" / "jnt_proto.gd").read_text(encoding="utf-8")
        backend = (GODOT / "backend" / "main.py").read_text(encoding="utf-8")
        for command in COMMANDS:
            self.assertIn(f'"{command}"', proto)
            self.assertIn(f'"{command}"', backend)
        for message_type in (
            "hello_ack",
            "config_data",
            "job_status",
            "job_progress",
            "job_finished",
            "config_error",
        ):
            self.assertIn(f'"{message_type}"', proto)
            self.assertIn(f'"{message_type}"', backend)

    def test_launcher_uses_godot_not_python_gui(self) -> None:
        launcher = (ROOT / "run_gui.bat").read_text(
            encoding="utf-8", errors="replace"
        )
        self.assertIn("Godot_v4.7.2-stable_win64", launcher)
        self.assertIn("godot_gui", launcher)
        self.assertNotIn("gui.py", launcher)
        self.assertTrue((GODOT / "THIRD_PARTY_NOTICES.md").is_file())
        self.assertTrue((GODOT / "backend" / "requirements.txt").is_file())

    def test_pages_wait_for_authenticated_hello_before_commands(self) -> None:
        net = (GODOT / "scripts" / "autoload" / "net_client.gd").read_text(
            encoding="utf-8"
        )
        self.assertIn("signal authenticated", net)
        self.assertIn("JntProto.MSG_HELLO_ACK", net)
        self.assertIn("set_auth_token", net)
        self.assertIn("send_hello", net)
        self.assertIn("hmac_digest", net)
        self.assertIn("constant_time_compare", net)
        self.assertIn("_handshake_nonce", net)
        self.assertIn('payload.get("proof"', net)
        self.assertIn("if not _authenticated:", net)
        self.assertIn("在认证成功前", net)
        for page in ("config_page.gd", "about_page.gd"):
            text = (GODOT / "scripts" / "pages" / page).read_text(encoding="utf-8")
            self.assertIn("NetClient.authenticated.connect", text)
            self.assertIn("NetClient.is_authenticated()", text)
        app = (GODOT / "scripts" / "app.gd").read_text(encoding="utf-8")
        self.assertIn("NetClient.send_hello()", app)
        launcher = (GODOT / "scripts" / "autoload" / "backend_launcher.gd").read_text(
            encoding="utf-8"
        )
        self.assertIn('"--auth-token-file"', launcher)
        self.assertIn("generate_random_bytes(32)", launcher)
        self.assertIn("State.AUTH", launcher)
        self.assertIn("_handle_auth_failure", launcher)

    def test_work_controls_are_below_the_folder_list(self) -> None:
        work = (GODOT / "scripts" / "pages" / "work_page.gd").read_text(
            encoding="utf-8"
        )
        table_pos = work.index("_table = TreeTable.new()")
        log_pos = work.index("_log = LogView.new()")
        for marker in (
            "_btn_start_all = _make_button",
            "_btn_stop_all = _make_button",
            "_btn_clear_all = _make_button",
            "_chk_continue = _make_check",
            "_ocr_mode_combo = _make_choice_combo",
            "_run_mode_combo = _make_choice_combo",
        ):
            with self.subTest(control=marker):
                position = work.index(marker)
                self.assertGreater(position, table_pos)
                self.assertLess(position, log_pos)
        for removed in ("_review_path_edit", "import_review", "校对稿"):
            self.assertNotIn(removed, work)
        self.assertNotIn('"value": "inherit"', (GODOT / "scripts" / "pages" / "config_page.gd").read_text(encoding="utf-8"))

    def test_work_run_options_share_one_row_and_default_to_continue_reuse_normal(self) -> None:
        work = (GODOT / "scripts" / "pages" / "work_page.gd").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "root.add_child(_toolbar_row([_chk_continue, _ocr_mode_combo, _run_mode_combo]))",
            work,
        )
        self.assertIn("_chk_continue.button_pressed = true", work)
        # First items are the defaults: reuse OCR and normal mode.
        self.assertIn('{"label": "复用 OCR", "value": OCR_MODE_REUSE}', work)
        self.assertIn('{"label": "重新 OCR", "value": OCR_MODE_REDO}', work)
        self.assertLess(
            work.index('{"label": "复用 OCR"'),
            work.index('{"label": "重新 OCR"'),
        )
        self.assertIn('{"label": "正常模式", "value": RUN_MODE_NORMAL}', work)
        self.assertLess(
            work.index('{"label": "正常模式"'),
            work.index('{"label": "仅解析"'),
        )
        self.assertIn("combo.select(0)", work)
        self.assertIn("item_selected.connect(_on_run_mode_changed)", work)
        self.assertIn("_ocr_mode_combo.disabled = locked", work)
        self.assertIn("_select_choice(_ocr_mode_combo, OCR_MODE_REUSE)", work)
        self.assertIn("跳过这一页继续处理其余页", work)
        self.assertIn("不会跳过翻译 API 错误", work)
        # Frontend logs show a receive-time HH:MM:SS stamp before every line;
        # the pipeline additionally emits explicit stage start/end times.
        self.assertIn("_log.show_timestamp = true", work)

    def test_config_save_bar_is_fixed_outside_the_scroll_content(self) -> None:
        config = (GODOT / "scripts" / "pages" / "config_page.gd").read_text(
            encoding="utf-8"
        )
        build_ui = config[config.index("func _build_ui()"):config.index("func _build_api_group()")]
        scroll_pos = build_ui.index("var scroll := ScrollContainer.new()")
        footer_pos = build_ui.index("var footer := PanelContainer.new()")
        groups_pos = build_ui.index("root.add_child(_build_paragraph_merge_group())")
        save_pos = build_ui.index('"保存配置", ActionButton.Role.PRIMARY')
        self.assertLess(scroll_pos, groups_pos)
        self.assertLess(groups_pos, footer_pos)
        self.assertLess(footer_pos, save_pos)
        self.assertIn("scroll.size_flags_vertical = Control.SIZE_EXPAND_FILL", build_ui)
        self.assertIn("add_child(scroll)", build_ui)
        self.assertNotIn("page.add_child(scroll)", build_ui)
        self.assertIn("add_child(footer)", build_ui)
        self.assertNotIn("page.add_child(footer)", build_ui)
        self.assertIn("footer.add_child(_footer_actions_row)", build_ui)
        self.assertIn("_footer_actions_row.add_child(footer_status)", build_ui)
        self.assertIn("_footer_actions_row.add_child(_restore_button)", build_ui)
        self.assertIn("_footer_actions_row.add_child(_save_button)", build_ui)
        self.assertIn("footer_status.size_flags_horizontal = Control.SIZE_EXPAND_FILL", build_ui)
        self.assertIn("footer_status.add_child(_dirty_label)", build_ui)
        self.assertIn("footer_status.add_child(_status)", build_ui)
        self.assertNotIn("_footer_actions_row.add_child(_status)", build_ui)
        self.assertNotIn("_footer_actions_grid", build_ui)
        self.assertNotIn("grid_leading", build_ui)
        self.assertNotIn("root.add_child(_footer_actions_row)", build_ui)
        self.assertNotIn("root.add_child(_status)", build_ui)

    def test_deepseek_only_config_and_auto_glossary_controls(self) -> None:
        config = (GODOT / "scripts" / "pages" / "config_page.gd").read_text(
            encoding="utf-8"
        )
        for value in ('"value": "off"', '"value": "low"', '"value": "high"', '"value": "max"'):
            self.assertIn(value, config)
        for removed in ('"value": "auto"', '"value": "minimal"', '"value": "medium"', '"value": "xhigh"'):
            self.assertNotIn(removed, config)
        self.assertIn('"glossary_generation.enabled": _generate_glossary_check.button_pressed', config)
        self.assertIn('"glossary_generation": {', config)
        self.assertIn('"enabled": _generate_glossary_check.button_pressed', config)
        self.assertIn('_provider_combo.disabled = true', config)
        self.assertIn('_protocol_combo.disabled = true', config)
        self.assertIn("当前仅使用 DeepSeek 官方 API", config)
        proto = (GODOT / "scripts" / "jnt_proto.gd").read_text(encoding="utf-8")
        self.assertIn('const STATUS_GLOSSARY := "glossary"', proto)
        self.assertIn('STATUS_GLOSSARY: "生成术语表"', proto)
        work = (GODOT / "scripts" / "pages" / "work_page.gd").read_text(encoding="utf-8")
        self.assertIn("解析 → 生成术语表 → 翻译", work)
        about = (GODOT / "scripts" / "pages" / "about_page.gd").read_text(
            encoding="utf-8"
        )
        for text in (config, about):
            for removed in ("旧版", "PaddleOCR", "已移除", "多 API"):
                self.assertNotIn(removed, text)
        project = (GODOT / "project.godot").read_text(encoding="utf-8")
        self.assertNotIn("多 API", project)
        self.assertIn("DeepSeek 翻译", project)
        self.assertIn("DeepSeek 翻译", about)

    def test_theme_cleanup_and_shared_page_components(self) -> None:
        theme_factory = (GODOT / "scripts" / "theme" / "theme_factory.gd").read_text(
            encoding="utf-8"
        )
        palette = (GODOT / "scripts" / "theme" / "theme_palette.gd").read_text(
            encoding="utf-8"
        )
        dead_types = (
            "TrendChart",
            "Switch",
            "LongPressButton",
            "DataTable",
            "CircularProgressBar",
            "MultiTrendChart",
            "PartitionIndicator",
            "IntensityMap",
        )
        for name in dead_types:
            self.assertNotIn(name, theme_factory)
            self.assertNotIn(name, palette)
        for prefix in ("CHART_", "CMAP_", "IMAP_"):
            self.assertNotIn(prefix, theme_factory)
            self.assertNotIn(prefix, palette)
        self.assertIsNone(re.search(r"\bColor\(\s*\d", theme_factory))
        self.assertFalse((GODOT / "scripts" / "ui" / "config_layout_column.gd").exists())

        for filename in (
            "page_frame.gd",
            "setting_row.gd",
            "action_button.gd",
            "action_button_grid.gd",
            "form_grid.gd",
            "status_text.gd",
        ):
            self.assertTrue((GODOT / "scripts" / "ui" / filename).is_file())

        for page_file in ("work_page.gd", "config_page.gd", "about_page.gd"):
            text = (GODOT / "scripts" / "pages" / page_file).read_text(
                encoding="utf-8"
            )
            self.assertIn("extends PageFrame", text)
            self.assertNotIn("Color(", text)
            self.assertNotIn("add_theme_font_size_override", text)
            self.assertIsNone(re.search(r"custom_minimum_size\s*=\s*Vector2\(\s*\d", text))
            self.assertIsNone(
                re.search(r'add_theme_constant_override\([^,]+,\s*\d', text)
            )
            for literal in ('"AccentButton"', '"GhostButton"', '"SuccessButton"', '"DangerButton"'):
                self.assertNotIn(literal, text)

        config = (GODOT / "scripts" / "pages" / "config_page.gd").read_text(
            encoding="utf-8"
        )
        self.assertIn("ActionButtonGrid.new()", config)
        self.assertIn("SettingRow.new(", config)
        self.assertIn("SettingRow.Layout.INLINE", config)
        self.assertIn("FormGrid.new()", config)
        self.assertIn("StatusText.new(", config)
        setting_row = (GODOT / "scripts" / "ui" / "setting_row.gd").read_text(
            encoding="utf-8"
        )
        self.assertIn("extends HBoxContainer", setting_row)
        self.assertNotIn("STACKED", setting_row)
        form_grid = (GODOT / "scripts" / "ui" / "form_grid.gd").read_text(
            encoding="utf-8"
        )
        self.assertIn("_effective_span", form_grid)
        self.assertIn("minimum_width", form_grid)
        work = (GODOT / "scripts" / "pages" / "work_page.gd").read_text(
            encoding="utf-8"
        )
        self.assertIn("ActionButton.new(", work)


if __name__ == "__main__":
    unittest.main()
