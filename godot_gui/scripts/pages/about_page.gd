class_name AboutPage
extends MarginContainer
## 关于页：项目说明、处理流程、环境信息与界面模板致谢。

const VERSION_FALLBACK := "v0.0.0"

var _env_label: Label
var _model_label: Label
var _refresh_button: Button
var _prepare_button: Button
var _loaded := false
var _loading_env := false
var _loading_models := false
var _env_request_id := 0
var _model_request_id := 0


func _init() -> void:
	_build_ui()


func _ready() -> void:
	NetClient.data_received.connect(_on_backend_message)
	NetClient.authenticated.connect(_on_connected)
	NetClient.disconnected.connect(_on_disconnected)
	visibility_changed.connect(_on_visibility_changed)
	_refresh_button.disabled = true
	_prepare_button.disabled = true
	if visible and NetClient.is_authenticated():
		_request_env()


func _build_ui() -> void:
	var scroll := ScrollContainer.new()
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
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
	sub.text = "日文轻小说翻译器 · 扫描图 OCR 与多 API 翻译流水线"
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
	box.add_theme_constant_override("separation", 6)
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
			+ "任务在后端按队列依次执行。"))
	box.add_child(_paragraph("输入文件夹本身不会被修改；输出写入它旁边的 _output 文件夹。"))
	return group


func _build_pipeline_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "处理流程"
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", 6)
	group.content.add_child(box)

	box.add_child(_bullet("默认用 NDLOCR-Lite 定位文本行、48px 识别模型逐行识别（保留竖排引号与标点，减少汉字误识）；在独立本地环境运行，不需要额外 OCR API 费用。"))
	box.add_child(_bullet("2.0.0 只保留 NDLOCR-Lite 检测 + 48px 识别这一种 OCR 后端；旧版 24px 识别与 PaddleOCR 已移除。"))
	box.add_child(_bullet("按几何位置剥离疑似振假名，过滤边缘噪声，按页面顺序重建段落与插图位置。"))
	box.add_child(_bullet("多 API 按块翻译，附带上下文与可选术语表；包含完整性校验与 SQLite 翻译缓存。"))
	box.add_child(_bullet("导出日文/中文 Markdown，插图复制到资源目录并以相对路径嵌入。"))
	box.add_child(_bullet("输出文件夹位于输入文件夹旁的「<文件夹名>_output」；中间结果与报告位于其中。"))
	box.add_child(_bullet("「仅解析」只生成 OCR 文本与日文 Markdown，不调用翻译 API。"))
	return group


func _build_env_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "后端环境"
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", 8)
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

	var row := HBoxContainer.new()
	box.add_child(row)
	_refresh_button = Button.new()
	_refresh_button.text = "刷新环境信息"
	_refresh_button.theme_type_variation = "GhostButton"
	_refresh_button.pressed.connect(_on_refresh)
	row.add_child(_refresh_button)
	_prepare_button = Button.new()
	_prepare_button.text = "准备 OCR 模型"
	_prepare_button.theme_type_variation = "GhostButton"
	_prepare_button.pressed.connect(_on_prepare_models)
	row.add_child(_prepare_button)
	return group


func _build_thanks_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "技术栈与致谢"
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", 6)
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


# ================================================================ 环境探测

func _on_visibility_changed() -> void:
	if visible and not _loaded and not _loading_env and NetClient.is_authenticated():
		_request_env()


func _on_connected() -> void:
	if visible and not _loaded and not _loading_env:
		_request_env()


func _on_disconnected() -> void:
	_loaded = false
	_loading_env = false
	_loading_models = false
	_env_request_id = 0
	_model_request_id = 0
	_env_label.text = "与后端断开连接；重连后会自动重新检测。"
	_refresh_button.disabled = true
	_prepare_button.disabled = true


func _on_refresh() -> void:
	if _loading_env:
		return
	_request_env()


func _on_prepare_models() -> void:
	if _loading_models or _loading_env or not NetClient.is_authenticated():
		return
	_loading_models = true
	_prepare_button.disabled = true
	_refresh_button.disabled = true
	_model_label.text = "正在下载并校验 OCR 模型，请稍候（首次准备约 180 MB）…"
	_model_request_id = NetClient.send_command(JntProto.CMD_MODEL_PREPARE, {})


func _request_env() -> void:
	if not NetClient.is_authenticated():
		_env_label.text = "后端尚未连接。"
		_refresh_button.disabled = true
		return
	_loading_env = true
	_loaded = false
	_env_label.text = "正在探测后端环境…"
	_refresh_button.disabled = true
	_prepare_button.disabled = true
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
			_loaded = true
			_refresh_button.disabled = false
			_prepare_button.disabled = _loading_models
			_env_label.text = _format_env(msg)
			_model_label.text = _format_models(msg.get("model_status", {}))
		JntProto.MSG_ACK:
			var cmd := str(msg.get("cmd", ""))
			if cmd == JntProto.CMD_MODEL_PREPARE or cmd == JntProto.CMD_MODEL_STATUS:
				if not _loading_models or int(msg.get("id", 0)) != _model_request_id:
					return
				_loading_models = false
				_refresh_button.disabled = false
				_prepare_button.disabled = false
				if bool(msg.get("ok", false)):
					_model_label.text = _format_models(msg.get("result", {}))
					if cmd == JntProto.CMD_MODEL_PREPARE:
						_request_env()
				else:
					_model_label.text = "OCR 模型准备失败：%s" % str(msg.get("error", "未知错误"))
		JntProto.MSG_ERROR:
			var error_id := int(msg.get("id", 0))
			if error_id != 0 and error_id == _env_request_id and _loading_env:
				_loading_env = false
				_loaded = false
				_refresh_button.disabled = false
				_prepare_button.disabled = _loading_models
				_env_label.text = "环境探测失败：%s" % str(msg.get("message", ""))
			elif error_id != 0 and error_id == _model_request_id and _loading_models:
				_loading_models = false
				_refresh_button.disabled = false
				_prepare_button.disabled = false
				_model_label.text = "模型操作失败：%s" % str(msg.get("message", ""))


func _format_env(info: Dictionary) -> String:
	var lines := PackedStringArray()
	lines.append("Python：%s（%s）" % [
		str(info.get("python", "?")),
		str(info.get("python_version", "?")),
	])

	lines.append("OCR 后端：%s" % str(info.get("ndlocr48_version", "NDLOCR-Lite 2.0.0 / 48px AR")))
	var ndlocr48_python := str(info.get("ndlocr48_python", ""))
	lines.append("NDLOCR+48px 环境：%s" % (ndlocr48_python if not ndlocr48_python.is_empty() else "未安装"))

	lines.append("httpx：%s · websockets：%s" % [
		str(info.get("httpx", "?")),
		str(info.get("websockets", "?")),
	])
	lines.append("配置文件：%s" % str(info.get("config_path", "?")))
	var cache_text := "已就绪" if bool(info.get("model_cache_exists", false)) else "尚未就绪（请先点击“准备 OCR 模型”）"
	lines.append("OCR 模型缓存：%s（%s）" % [str(info.get("model_cache", "?")), cache_text])
	lines.append("项目目录：%s" % str(info.get("project_root", "?")))
	var app_version := str(info.get("version", "")).strip_edges()
	if app_version.is_empty():
		app_version = _read_version()
	elif not app_version.begins_with("v"):
		app_version = "v" + app_version
	lines.append("界面版本：%s · Godot %s · 后端协议 %s" % [
		app_version,
		_engine_version(),
		str(info.get("backend_version", "?")),
	])
	return "\n".join(lines)


func _format_models(status: Variant) -> String:
	if typeof(status) != TYPE_DICTIONARY or not status.has("models"):
		return "OCR 模型状态：尚未探测。"
	var data: Dictionary = status
	var backend_label := str(data.get("label", "NDLOCR-Lite"))
	var lines := PackedStringArray()
	if bool(data.get("ready", false)):
		lines.append("%s 模型：全部就绪（完整性校验通过）" % backend_label)
	else:
		lines.append("%s 模型：尚未就绪（请点击“准备 OCR 模型”）" % backend_label)
	lines.append("缓存目录：%s" % str(data.get("official_models_dir", "?")))
	for item in data.get("models", []):
		if typeof(item) != TYPE_DICTIONARY:
			continue
		var state := str(item.get("state", ""))
		var state_text := "就绪" if state == "ready" else ("缺失" if state == "missing" else "损坏")
		lines.append("• %s：%s" % [str(item.get("id", "?")), state_text])
		for error in item.get("errors", []):
			lines.append("    %s" % str(error))
	for message in data.get("messages", []):
		lines.append(str(message))
	return "\n".join(lines)


func _engine_version() -> String:
	var info := Engine.get_version_info()
	return "%d.%d.%d" % [
		int(info.get("major", 0)),
		int(info.get("minor", 0)),
		int(info.get("patch", 0)),
	]
