class_name AboutPage
extends PageFrame
## 关于页：只读展示项目说明、处理流程、后端环境与界面模板致谢。
## OCR 环境的状态检测与准备操作在配置页；本页只展示探测结果，不提供按钮。

const VERSION_FALLBACK := "v0.0.0"

var _env_label: Label
var _model_label: Label
var _loading_env := false
var _env_request_id := 0


func _init() -> void:
	_build_ui()


func _ready() -> void:
	NetClient.data_received.connect(_on_backend_message)
	NetClient.authenticated.connect(_on_connected)
	NetClient.disconnected.connect(_on_disconnected)
	visibility_changed.connect(_on_visibility_changed)
	if visible and NetClient.is_authenticated():
		_request_env()


func _build_ui() -> void:
	var scroll := ScrollContainer.new()
	scroll.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	scroll.size_flags_vertical = Control.SIZE_EXPAND_FILL
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	scroll.vertical_scroll_mode = ScrollContainer.SCROLL_MODE_RESERVE
	add_child(scroll)

	var root := VBoxContainer.new()
	root.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	root.add_theme_constant_override("separation", ThemePalette.SEP_BOX)
	scroll.add_child(root)

	var title := Label.new()
	title.text = "关于"
	title.theme_type_variation = "PageTitle"
	root.add_child(title)

	var sub := Label.new()
	sub.text = "日文轻小说翻译器 · 扫描图 OCR 与 DeepSeek 翻译流水线"
	sub.theme_type_variation = "Subtitle"
	root.add_child(sub)

	root.add_child(_build_project_group())
	root.add_child(_build_pipeline_group())
	root.add_child(_build_env_group())
	root.add_child(_build_thanks_group())


func _build_project_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "项目"
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", ThemePalette.SEP_SMALL)
	group.content.add_child(box)

	var version := Label.new()
	version.text = "版本 %s" % _read_version()
	version.theme_type_variation = "ValueText"
	box.add_child(version)

	box.add_child(_paragraph(
			"把一整本日文扫描图文件夹交给它：自动识别、整理、翻译，并按原位置插入插图，"
			+ "输出日文与中文 Markdown。"))
	box.add_child(_paragraph(
			"输入只接受文件夹（第一层直接包含扫描图）；一次可加入多个文件夹，"
			+ "一本书完成 OCR 与文本整理后，下一本即可开始 OCR，"
			+ "前一本书继续后续流程。"))
	box.add_child(_paragraph("输入文件夹本身不会被修改；输出写入它旁边的 _output 文件夹。"))
	return group


func _build_pipeline_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "处理流程"
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", ThemePalette.SEP_SMALL)
	group.content.add_child(box)

	box.add_child(_bullet("默认用 NDLOCR-Lite 定位文本行、48px 识别模型逐行识别（保留竖排引号与标点，减少汉字误识）；在独立本地环境运行，不需要额外 OCR API 费用。"))
	box.add_child(_bullet("按几何位置剥离疑似振假名，过滤边缘噪声，按页面顺序重建段落与插图位置。"))
	box.add_child(_bullet("使用 DeepSeek 按块翻译，附带上下文与可选术语表；包含完整性校验与 SQLite 翻译缓存。"))
	box.add_child(_bullet("导出日文/中文 Markdown，插图复制到资源目录并以相对路径嵌入。"))
	box.add_child(_bullet("输出文件夹位于输入文件夹旁的「<文件夹名>_output」；中间结果与报告位于其中。"))
	box.add_child(_bullet("「仅解析」只生成 OCR 文本与日文 Markdown，不调用翻译 API。"))
	return group


func _build_env_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "后端环境"
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", ThemePalette.SEP_BOX)
	group.content.add_child(box)

	_env_label = Label.new()
	_env_label.text = "连接后端后自动检测环境。"
	_env_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_env_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	box.add_child(_env_label)

	_model_label = Label.new()
	_model_label.text = "OCR 模型状态：连接后端后检测。"
	_model_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_model_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	box.add_child(_model_label)
	return group


func _build_thanks_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "技术栈与致谢"
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", ThemePalette.SEP_SMALL)
	group.content.add_child(box)

	box.add_child(_paragraph(
		"Godot 4.7 · GDScript · Python · NDLOCR-Lite 检测 + 48px 识别 · DeepSeek API · "
			+ "httpx · websockets · Pillow · NumPy · SQLite"))
	box.add_child(_paragraph(
			"Godot 界面模板来自 distanrive 的 Godot4GUI 与 DeepScribe（均为 MIT 许可，"
			+ "Copyright (c) 2026 distanrive）；本项目在此基础上按当前需求重新组织。"
			+ "许可证全文见项目内 godot_gui/THIRD_PARTY_NOTICES.md。"))
	return group


func _paragraph(text: String) -> Label:
	var label := Label.new()
	label.text = text
	label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	return label


func _bullet(text: String) -> Label:
	return _paragraph("• " + text)


func _read_version() -> String:
	var text := FileAccess.get_file_as_string(
			ProjectSettings.globalize_path("res://").path_join("../version"))
	return ("v" + text.strip_edges()) if not text.strip_edges().is_empty() else VERSION_FALLBACK


# ================================================================ 只读环境探测

func _on_visibility_changed() -> void:
	if visible and not _loading_env and NetClient.is_authenticated():
		_request_env()


func _on_connected() -> void:
	if visible and not _loading_env:
		_request_env()


func _on_disconnected() -> void:
	_loading_env = false
	_env_request_id = 0
	_env_label.text = "与后端断开连接；重连后会自动重新检测。"
	_model_label.text = "OCR 模型状态：等待后端连接。"


func _request_env() -> void:
	if not NetClient.is_authenticated():
		_env_label.text = "后端尚未连接。"
		return
	_loading_env = true
	_env_label.text = "正在探测后端环境…"
	_model_label.text = "OCR 模型状态：正在检测…"
	_env_request_id = NetClient.send_command(JntProto.CMD_ENV_PROBE, {})


func _on_backend_message(payload: Variant) -> void:
	if typeof(payload) != TYPE_DICTIONARY:
		return
	var msg: Dictionary = payload
	match str(msg.get("type", "")):
		JntProto.MSG_ENV_INFO:
			if int(msg.get("id", 0)) != _env_request_id:
				return
			_loading_env = false
			_env_label.text = OcrEnvironmentFormat.format_details(
					msg, _read_version(), _engine_version())
			_model_label.text = OcrEnvironmentFormat.format_models(msg.get("model_status", {}))
		JntProto.MSG_ERROR:
			var error_id := int(msg.get("id", 0))
			if error_id != 0 and error_id == _env_request_id and _loading_env:
				_loading_env = false
				_env_label.text = "环境探测失败：%s" % str(msg.get("message", ""))
				_model_label.text = "OCR 模型状态：未能取得。"


func _engine_version() -> String:
	var info := Engine.get_version_info()
	return "%d.%d.%d" % [
		int(info.get("major", 0)),
		int(info.get("minor", 0)),
		int(info.get("patch", 0)),
	]
