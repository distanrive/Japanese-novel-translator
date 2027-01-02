extends Control
## 日文轻小说翻译器主界面外壳：左侧导航 + 右侧页面栈 + 底部后端状态条。
##
## 业务逻辑都在 pages/*.gd，配置与作业调度都在 Python WebSocket 后端。

const NAV_ITEMS := [
	{"key": "work", "text": "工作"},
	{"key": "config", "text": "配置"},
	{"key": "about", "text": "关于"},
]

const VERSION_FALLBACK := "v0.0.0"
const WINDOW_TITLE := "日文轻小说翻译器"
const REQUIRED_GODOT_MAJOR := 4
const REQUIRED_GODOT_MINOR := 7

var _stack: StackedContainer
var _nav_buttons: Dictionary = {}
var _pages: Dictionary = {}
var _backend_label: StatusText
var _retry_button: Button
var _restore_window_button: ActionButton


func _ready() -> void:
	_check_godot_version()
	_build_ui()

	BackendLauncher.status_changed.connect(_on_backend_status)
	BackendLauncher.launch_failed.connect(_on_backend_failed)
	NetClient.connected.connect(_on_connected)
	NetClient.disconnected.connect(_on_disconnected)

	NetClient.connect_to()
	_show_page(_initial_page())
	_refresh_backend_label(BackendLauncher.status_text(), BackendLauncher.status_level())
	await AppShell.set_window_title(WINDOW_TITLE)


func _check_godot_version() -> void:
	var info := Engine.get_version_info()
	var major := int(info.get("major", 0))
	var minor := int(info.get("minor", 0))
	if major != REQUIRED_GODOT_MAJOR or minor != REQUIRED_GODOT_MINOR:
		var message := "本项目需要 Godot %d.%d.x（推荐 4.7.2），当前为 %s；界面/脚本可能不兼容。" % [
			REQUIRED_GODOT_MAJOR, REQUIRED_GODOT_MINOR, _engine_version_text(info)]
		push_warning(message)
		print("[GodotVersion] " + message)


func _engine_version_text(info: Dictionary) -> String:
	return "%d.%d.%d" % [
		int(info.get("major", 0)), int(info.get("minor", 0)), int(info.get("patch", 0))]


func _initial_page() -> String:
	# 自测/截图辅助：Godot ... -- --only=config（页面仍全部创建）。
	for arg in OS.get_cmdline_user_args():
		var page := ""
		if arg.begins_with("--only="):
			page = arg.substr("--only=".length())
		elif arg.begins_with("--page="):
			page = arg.substr("--page=".length())
		if _pages.has(page):
			return page
	return "work"


func _build_ui() -> void:
	var root := HBoxContainer.new()
	root.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	root.add_theme_constant_override("separation", 0)
	add_child(root)

	root.add_child(_build_sidebar())

	var right := VBoxContainer.new()
	right.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	right.add_theme_constant_override("separation", 0)
	root.add_child(right)

	# 页面一次建好：工作页必须持续接收后端的进度与日志消息。
	_stack = StackedContainer.new()
	_stack.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_stack.size_flags_vertical = Control.SIZE_EXPAND_FILL
	right.add_child(_stack)

	var work := WorkPage.new()
	var config := ConfigPage.new()
	var about := AboutPage.new()
	_pages["work"] = work
	_pages["config"] = config
	_pages["about"] = about
	for key in ["work", "config", "about"]:
		_stack.add_page(_pages[key])

	right.add_child(_build_status_bar())


func _build_sidebar() -> PanelContainer:
	var panel := PanelContainer.new()
	panel.theme_type_variation = "SidebarPanel"
	panel.custom_minimum_size.x = ThemePalette.NAV_W

	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", ThemePalette.NAV_SEP)
	panel.add_child(box)

	var brand := Label.new()
	brand.text = "轻小说翻译器"
	brand.theme_type_variation = "SectionTitle"
	brand.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	box.add_child(brand)

	var sub := Label.new()
	sub.text = "日文扫描图 → Markdown"
	sub.theme_type_variation = "Caption"
	sub.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	box.add_child(sub)

	box.add_child(HSeparator.new())

	var group := ButtonGroup.new()
	for item in NAV_ITEMS:
		var button := Button.new()
		button.text = str(item["text"])
		button.theme_type_variation = "NavButton"
		button.toggle_mode = true
		button.button_group = group
		button.alignment = HORIZONTAL_ALIGNMENT_LEFT
		button.custom_minimum_size.y = ThemePalette.NAV_ITEM_H
		button.focus_mode = Control.FOCUS_NONE
		button.pressed.connect(_show_page.bind(str(item["key"])))
		_nav_buttons[item["key"]] = button
		box.add_child(button)

	var spacer := Control.new()
	spacer.size_flags_vertical = Control.SIZE_EXPAND_FILL
	box.add_child(spacer)

	box.add_child(HSeparator.new())
	_restore_window_button = ActionButton.new(
			"恢复窗口大小", ActionButton.Role.SECONDARY)
	_restore_window_button.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_restore_window_button.tooltip_text = "把窗口恢复到默认大小；若当前已最大化，会先恢复为普通窗口。"
	_restore_window_button.set_meta("window_restore_button", true)
	_restore_window_button.pressed.connect(
			func(): AppShell.restore_window_size())
	box.add_child(_restore_window_button)
	var scale_label := Label.new()
	scale_label.text = "界面缩放"
	scale_label.theme_type_variation = "Caption"
	scale_label.set_meta("ui_scale_label", true)
	box.add_child(scale_label)
	box.add_child(UiScaleOption.new())

	box.add_child(HSeparator.new())
	var version_label := Label.new()
	version_label.text = _read_version()
	version_label.theme_type_variation = "Caption"
	version_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	version_label.tooltip_text = "界面：Godot 4.7\n后端：Python WebSocket + 本地 NDLOCR 检测/48px 识别 OCR + DeepSeek 翻译"
	box.add_child(version_label)
	return panel


func _build_status_bar() -> PanelContainer:
	var panel := PanelContainer.new()
	panel.custom_minimum_size.y = ThemePalette.STATUS_BAR_H
	panel.clip_contents = true

	var box := HBoxContainer.new()
	box.add_theme_constant_override("separation", ThemePalette.STATUS_BAR_GAP)
	panel.add_child(box)

	var caption := Label.new()
	caption.text = "后端"
	caption.theme_type_variation = "Caption"
	box.add_child(caption)

	_backend_label = StatusText.new(false)
	_backend_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_backend_label.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	_backend_label.autowrap_mode = TextServer.AUTOWRAP_OFF
	_backend_label.clip_text = true
	_backend_label.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	box.add_child(_backend_label)

	_retry_button = ActionButton.new("启动后端", ActionButton.Role.TERTIARY)
	_retry_button.visible = false
	_retry_button.pressed.connect(func(): BackendLauncher.ensure_running(true))
	box.add_child(_retry_button)
	return panel


# ================================================================ 页面切换

func _show_page(key: String) -> void:
	if not _pages.has(key):
		return
	_stack.set_page_index(["work", "config", "about"].find(key))
	var button: Button = _nav_buttons[key]
	if not button.button_pressed:
		button.button_pressed = true


# ================================================================ 后端状态

func _on_backend_status(text: String, level: String) -> void:
	_refresh_backend_label(text, level)
	_retry_button.visible = level == "error"


func _on_backend_failed(reason: String) -> void:
	var full := reason.strip_edges()
	var first_line := full.split("\n")[0].strip_edges()
	_refresh_backend_label("后端启动失败：%s" % first_line, "error")
	_backend_label.tooltip_text = full
	if _pages.has("work"):
		_pages["work"].append_external_log("ERROR", "后端启动失败：%s" % full)


func _on_connected() -> void:
	NetClient.send_hello()


func _on_disconnected() -> void:
	_refresh_backend_label("与后端断开，正在重连…", "warn")


func _refresh_backend_label(text: String, level: String) -> void:
	_backend_label.set_status(text, level)


func _read_version() -> String:
	var text := FileAccess.get_file_as_string(
			ProjectSettings.globalize_path("res://").path_join("../version"))
	return ("v" + text.strip_edges()) if not text.strip_edges().is_empty() else VERSION_FALLBACK


# ================================================================ 收尾

func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_CLOSE_REQUEST:
		if _pages.has("work"):
			_pages["work"].shutdown()
