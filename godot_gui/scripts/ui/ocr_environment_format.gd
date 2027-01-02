class_name OcrEnvironmentFormat
extends RefCounted
## OCR 环境探测结果 → 界面文字。关于页显示完整只读信息，配置页显示状态摘要。
## 只格式化后端真实返回，不推断未返回的版本或安装体积。


static func format_details(info: Dictionary, fallback_version: String,
		engine_version: String) -> String:
	var lines := PackedStringArray()
	lines.append("Python：%s（%s）" % [
		str(info.get("python", "?")),
		str(info.get("python_version", "?")),
	])
	lines.append("OCR 后端：%s" % str(info.get("ndlocr48_version", "未知")))
	var ndlocr48_python := str(info.get("ndlocr48_python", ""))
	lines.append("NDLOCR+48px 环境：%s" % (
			ndlocr48_python if not ndlocr48_python.is_empty() else "未安装"))
	lines.append("httpx：%s · websockets：%s" % [
		str(info.get("httpx", "?")),
		str(info.get("websockets", "?")),
	])
	lines.append("配置文件：%s" % str(info.get("config_path", "?")))
	var cache_ready := bool(info.get("model_cache_exists", false))
	lines.append("OCR 模型缓存：%s（%s）" % [
		str(info.get("model_cache", "?")),
		"已就绪" if cache_ready else "尚未就绪",
	])
	lines.append("项目目录：%s" % str(info.get("project_root", "?")))
	var app_version := str(info.get("version", "")).strip_edges()
	if app_version.is_empty():
		app_version = fallback_version
	elif not app_version.begins_with("v"):
		app_version = "v" + app_version
	lines.append("界面版本：%s · Godot %s · 后端协议 %s" % [
		app_version,
		engine_version,
		str(info.get("backend_version", "?")),
	])
	return "\n".join(lines)


static func format_models(status: Variant) -> String:
	if typeof(status) != TYPE_DICTIONARY or not status.has("models"):
		return "OCR 模型状态：尚未探测。"
	var data: Dictionary = status
	var backend_label := str(data.get("label", "NDLOCR-Lite"))
	var lines := PackedStringArray()
	if bool(data.get("ready", false)):
		lines.append("%s 模型：全部就绪（完整性校验通过）" % backend_label)
	else:
		lines.append("%s 模型：尚未就绪（请在配置页准备 OCR 环境与模型）" % backend_label)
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


## 配置页的当前状态摘要：标题、状态语义、简短详情与是否全部就绪。
static func summary(info: Dictionary) -> Dictionary:
	var status: Dictionary = {}
	if typeof(info.get("model_status", null)) == TYPE_DICTIONARY:
		status = info.get("model_status")
	var ready := bool(status.get("ready", info.get("model_cache_exists", false)))
	var venv_ready := bool(status.get("venv_ready", not str(info.get("ndlocr48_python", "")).is_empty()))
	var models: Array = []
	if typeof(status.get("models", null)) == TYPE_ARRAY:
		models = status.get("models")
	var ready_models := 0
	for item in models:
		if typeof(item) == TYPE_DICTIONARY and str(item.get("state", "")) == "ready":
			ready_models += 1
	var title := "OCR 环境与模型已就绪"
	var tone := "ok"
	if not ready:
		if not venv_ready:
			title = "OCR 环境尚未安装"
		else:
			title = "OCR 环境已安装，模型或校验尚未就绪"
		tone = "warn"
	var python_path := str(info.get("ndlocr48_python", "")).strip_edges()
	var backend_version := str(info.get("ndlocr48_version", "")).strip_edges()
	var lines := PackedStringArray()
	lines.append("运行环境：%s" % (python_path if not python_path.is_empty() else "未安装"))
	lines.append("识别后端：NDLOCR-Lite %s" % (
			backend_version if not backend_version.is_empty() else "（版本未知）"))
	if not models.is_empty():
		lines.append("模型校验：%d/%d 就绪" % [ready_models, models.size()])
	else:
		lines.append("模型校验：尚未探测")
	var cache_dir := str(status.get("official_models_dir", info.get("model_cache", ""))).strip_edges()
	if not cache_dir.is_empty():
		lines.append("缓存目录：%s" % cache_dir)
	return {
		"ready": ready,
		"title": title,
		"tone": tone,
		"detail": "\n".join(lines),
	}
