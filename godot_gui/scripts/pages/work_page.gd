class_name WorkPage
extends PageFrame
## 工作页：加入整本扫描图文件夹 -> 按 OCR 整理完成接续 -> 看进度与日志。
##
## 输入单位固定为文件夹（见 FolderDropZone）。每个文件夹作为一整本处理，
## 后端默认按 OCR 整理完成接续：同一时刻只让一本书做 OCR/文本整理，完成后
## 下一本开始 OCR，前一本继续术语表、翻译、合并与导出。无需开关。
## 页面只根据后端广播更新行状态。

const COL_NAME := 0
const COL_STATUS := 1
const COL_PROGRESS := 2
const COL_ACTION := 3
const OCR_MODE_REUSE := "reuse"
const OCR_MODE_REDO := "redo"
const RUN_MODE_NORMAL := "normal"
const RUN_MODE_PARSE := "parse"
const RUN_MODE_TRANSLATE := "translate"
const RUN_MODE_EXPORT := "export"
const STAGE_ORDER := ["ocr", "translate", "merge"]
const STAGE_TEXT := {
	"ocr": "OCR",
	"translate": "翻译",
	"merge": "合并",
}

var _table: TreeTable
var _log: LogView
var _drop: FolderDropZone
var _summary: Label
## 阶段名 -> ProgressBar；列表“进度”列仍是任务总百分比。
var _stage_bars: Dictionary = {}
## 当前阶段条显示的是哪个文件夹；选中项优先，未选中时跟随最近更新。
var _progress_path := ""
var _selected_path := ""
var _follow_path := ""

var _btn_start_all: Button
var _btn_stop_all: Button
var _btn_clear_all: Button
var _chk_continue: CheckBox
var _ocr_mode_combo: OptionButton
var _run_mode_combo: OptionButton

## path -> {item, status, active, percent, output_dir, progress_message, stage_state}
var _files: Dictionary = {}


func _init() -> void:
	_build_ui()


func _ready() -> void:
	NetClient.data_received.connect(_on_backend_message)
	NetClient.disconnected.connect(_on_backend_disconnected)
	_refresh_buttons()
	_refresh_summary()


func _build_ui() -> void:
	var root := VBoxContainer.new()
	root.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	root.size_flags_vertical = Control.SIZE_EXPAND_FILL
	root.add_theme_constant_override("separation", ThemePalette.SEP_BOX)
	add_child(root)

	# ---- 输入：只接受文件夹 ----
	_drop = FolderDropZone.new()
	_drop.custom_minimum_size.y = ThemePalette.WORK_DROP_H
	_drop.folders_added.connect(_on_folders_added)
	root.add_child(_drop)

	# ---- 队列标题 + 汇总 ----
	var head := HBoxContainer.new()
	root.add_child(head)
	var title := Label.new()
	title.text = "文件夹队列"
	title.theme_type_variation = "SectionTitle"
	head.add_child(title)
	var spacer := Control.new()
	spacer.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	head.add_child(spacer)
	_summary = Label.new()
	_summary.theme_type_variation = "Caption"
	head.add_child(_summary)

	# ---- 表格 ----
	var scroll := ScrollContainer.new()
	scroll.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	scroll.size_flags_vertical = Control.SIZE_EXPAND_FILL
	scroll.size_flags_stretch_ratio = ThemePalette.WORK_TABLE_RATIO
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	scroll.vertical_scroll_mode = ScrollContainer.SCROLL_MODE_AUTO
	root.add_child(scroll)

	_table = TreeTable.new()
	_table.set_columns(
		PackedStringArray(["文件夹", "状态", "进度", "操作"]),
		PackedFloat32Array([
			0.0,
			ThemePalette.WORK_TABLE_COL_STATUS,
			ThemePalette.WORK_TABLE_COL_PROGRESS,
			ThemePalette.WORK_TABLE_COL_ACTION,
		]))
	_table.set_flex_column(COL_NAME)
	_table.set_min_width(ThemePalette.WORK_TABLE_MIN_W)
	_table.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_table.cell_action_pressed.connect(_on_row_action)
	_table.item_selected.connect(_on_table_item_selected)
	scroll.add_child(_table)

	# ---- 文件夹列表下方的批量操作与本次运行选项 ----
	_btn_start_all = _make_button("全部开始", ActionButton.Role.SUCCESS, _on_start_all)
	_btn_start_all.tooltip_text = "开始所有未完成、失败或已取消的文件夹（已完成的请单独点「重跑」）"
	_btn_stop_all = _make_button("全部停止", ActionButton.Role.DANGER, _on_stop_all)
	_btn_stop_all.tooltip_text = "取消排队中的任务并终止所有正在处理的任务"
	_btn_clear_all = _make_button("全部删除", ActionButton.Role.SECONDARY, _on_clear_all)
	_btn_clear_all.tooltip_text = "停止全部任务并清空列表（不会删除磁盘上的任何文件）"
	root.add_child(_toolbar_row([_btn_start_all, _btn_stop_all, _btn_clear_all]))

	_chk_continue = _make_check("失败页跳过并继续",
			"勾选（默认）：某页图片预检或 OCR 失败时，把该页记入 failed_pages.csv，"
			+ "跳过这一页继续处理其余页；失败页不进入翻译和导出，任务最终成功但带警告。\n"
			+ "取消勾选：遇到第一个页级失败立即停止整个任务。\n"
			+ "这只针对 OCR 阶段的单页错误，不会跳过翻译 API 错误或整本任务级错误。"
			+ "下一次正常重跑会再次尝试可重试的 OCR 失败页；图片本身损坏需先修复。")
	_chk_continue.button_pressed = true
	_ocr_mode_combo = _make_choice_combo([
		{"label": "复用 OCR", "value": OCR_MODE_REUSE},
		{"label": "重新 OCR", "value": OCR_MODE_REDO},
	])
	_ocr_mode_combo.tooltip_text = (
		"复用 OCR（默认）：复用兼容的 OCR 缓存，只对缺失或失效的页面重新识别，不丢弃已完成的结果。\n"
		+ "重新 OCR：忽略已有 OCR 缓存，重新识别所有页面；更换 OCR 设备、模型或增强参数后使用。")
	_run_mode_combo = _make_choice_combo([
		{"label": "正常模式", "value": RUN_MODE_NORMAL},
		{"label": "仅解析", "value": RUN_MODE_PARSE},
		{"label": "仅翻译", "value": RUN_MODE_TRANSLATE},
		{"label": "仅导出", "value": RUN_MODE_EXPORT},
	])
	_run_mode_combo.tooltip_text = (
	"正常模式：OCR → 解析 → 生成术语表 → 翻译 → 导出（默认）。\n"
	+ "仅解析：只做 OCR 和日文 Markdown 导出，不调用翻译 API。\n"
	+ "仅翻译：不加载 OCR 模型，要求已有完整兼容的 OCR 缓存，重新生成术语表并翻译导出；缓存缺失/不兼容会报错。\n"
		+ "仅导出：不调用 OCR/翻译 API，从已有 OCR 与译文缓存重新导出。\n"
		+ "仅翻译/仅导出必须复用已有 OCR，OCR 方式会锁定为“复用 OCR”。\n"
		+ "正常模式 + 复用 OCR 也会复用已有缓存并翻译；区别是它仍会补识别缺失/失效页，并执行必要的 OCR 质量重识别。")
	_run_mode_combo.item_selected.connect(_on_run_mode_changed)
	root.add_child(_toolbar_row([_chk_continue, _ocr_mode_combo, _run_mode_combo]))
	_on_run_mode_changed(_run_mode_combo.selected)

	# ---- 日志 ----
	var log_head := HBoxContainer.new()
	root.add_child(log_head)
	var log_title := Label.new()
	log_title.text = "日志"
	log_title.theme_type_variation = "SectionTitle"
	log_head.add_child(log_title)
	var log_spacer := Control.new()
	log_spacer.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	log_head.add_child(log_spacer)
	var btn_clear_log := ActionButton.new(
			"清空日志", ActionButton.Role.TERTIARY, ActionButton.SizePreset.INLINE)
	btn_clear_log.pressed.connect(_clear_log)
	log_head.add_child(btn_clear_log)

	# 各阶段独立进度条：日志只保留阶段/警告，逐页明细留在本地
	# run_detail.log；列表“进度”列仍显示任务总百分比。
	var stage_row := HBoxContainer.new()
	stage_row.add_theme_constant_override("separation", ThemePalette.SEP_BOX)
	root.add_child(stage_row)
	var stage_title := Label.new()
	stage_title.text = "阶段进度"
	stage_title.theme_type_variation = "Caption"
	stage_title.tooltip_text = (
		"选中文件夹时显示该文件夹的阶段进度；未选中时跟随最近更新的任务。")
	stage_row.add_child(stage_title)
	_stage_bars.clear()
	for phase in STAGE_ORDER:
		var cell := HBoxContainer.new()
		cell.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		cell.add_theme_constant_override("separation", ThemePalette.WORK_STAGE_CELL_GAP)
		var stage_label := Label.new()
		stage_label.text = str(STAGE_TEXT.get(phase, phase))
		stage_label.theme_type_variation = "Caption"
		stage_label.custom_minimum_size.x = ThemePalette.WORK_STAGE_LABEL_W
		cell.add_child(stage_label)
		var bar := ProgressBar.new()
		bar.custom_minimum_size = Vector2(
				ThemePalette.WORK_STAGE_BAR_MIN_W, ThemePalette.WORK_STAGE_BAR_H)
		bar.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		bar.size_flags_vertical = Control.SIZE_SHRINK_CENTER
		bar.max_value = 100.0
		bar.value = 0.0
		bar.show_percentage = false
		bar.tooltip_text = "%s：未开始" % stage_label.text
		cell.add_child(bar)
		stage_row.add_child(cell)
		_stage_bars[phase] = bar

	_log = LogView.new()
	_log.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_log.size_flags_vertical = Control.SIZE_EXPAND_FILL
	_log.size_flags_stretch_ratio = ThemePalette.WORK_LOG_RATIO
	_log.custom_minimum_size.y = ThemePalette.LOG_MIN_H
	_log.show_timestamp = true
	_log.follow = true
	root.add_child(_log)


func _make_button(text: String, role: ActionButton.Role, handler: Callable) -> ActionButton:
	var button := ActionButton.new(text, role, ActionButton.SizePreset.TOOLBAR)
	button.pressed.connect(handler)
	return button


func _make_check(text: String, tip: String) -> CheckBox:
	var check := CheckBox.new()
	check.text = text
	check.tooltip_text = tip
	return check


func _toolbar_row(children: Array) -> HBoxContainer:
	var row := HBoxContainer.new()
	row.alignment = BoxContainer.ALIGNMENT_CENTER
	row.add_theme_constant_override("separation", ThemePalette.SEP_TOOLBAR)
	for child in children:
		row.add_child(child)
	return row


func _make_choice_combo(items: Array) -> OptionButton:
	var combo := OptionButton.new()
	for item in items:
		combo.add_item(str(item["label"]))
		combo.set_item_metadata(combo.item_count - 1, str(item["value"]))
	combo.select(0)
	return combo


func _choice_value(combo: OptionButton) -> String:
	if combo.selected < 0:
		return ""
	return str(combo.get_item_metadata(combo.selected))


func _select_choice(combo: OptionButton, value: String) -> void:
	for index in range(combo.item_count):
		if str(combo.get_item_metadata(index)) == value:
			combo.select(index)
			return


func _on_run_mode_changed(_index: int) -> void:
	var mode := _choice_value(_run_mode_combo)
	var locked := mode == RUN_MODE_TRANSLATE or mode == RUN_MODE_EXPORT
	if locked:
		_select_choice(_ocr_mode_combo, OCR_MODE_REUSE)
	_ocr_mode_combo.disabled = locked


# ================================================================ 表格行

func _on_folders_added(paths: PackedStringArray) -> void:
	var added := 0
	for path in paths:
		if _files.has(path):
			_append_log("system", "INFO", "文件夹已在队列中：%s" % path.get_file())
			continue
		_create_file_row(path)
		added += 1
		_append_log("system", "INFO", "已添加文件夹：%s" % path.get_file())
	_refresh_buttons()
	_refresh_summary()
	if added > 0:
		_append_log("system", "INFO", "等待开始：共 %d 个文件夹" % _files.size())


func _create_file_row(path: String) -> void:
	var item := _table.create_item()
	item.set_cells(PackedStringArray([
		path.get_file(),
		JntProto.status_text(JntProto.STATUS_IDLE),
		"—",
		"",
	]))
	item.set_metadata(path)
	item.set_cell_tooltip(COL_NAME, path)
	_files[path] = {
		"item": item,
		"status": JntProto.STATUS_IDLE,
		"active": false,
		"percent": 0.0,
		"output_dir": "",
		"progress_message": "",
		"stage_state": _new_stage_state(),
	}
	_set_status(path, JntProto.STATUS_IDLE)
	item.set_cell_tooltip(COL_PROGRESS, "尚未开始")
	_set_row_actions(path)


func _set_status(path: String, status: String) -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty():
		return
	info["status"] = status
	var item: TreeTableItem = info["item"]
	item.set_text(COL_STATUS, JntProto.status_text(status))
	item.set_cell_color(COL_STATUS, JntProto.status_color(status))
	_refresh_summary()


func _set_active(path: String, active: bool) -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty() or bool(info["active"]) == active:
		return
	info["active"] = active
	_set_row_actions(path)
	_refresh_buttons()


func _set_progress(path: String, percent: float, message: String = "") -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty():
		return
	percent = clampf(percent, 0.0, 100.0)
	info["percent"] = percent
	info["progress_message"] = message
	var item: TreeTableItem = info["item"]
	item.set_text(COL_PROGRESS, "%d%%" % int(round(percent)))
	if not message.is_empty():
		item.set_cell_tooltip(COL_PROGRESS, message)
	_refresh_summary()


func _set_stage_bar(phase: String, value: float, tooltip: String) -> void:
	var bar: ProgressBar = _stage_bars.get(phase)
	if bar == null:
		return
	bar.value = clampf(value, 0.0, 100.0)
	bar.tooltip_text = tooltip


func _new_stage_state() -> Dictionary:
	var values := {}
	var tooltips := {}
	for phase in STAGE_ORDER:
		values[phase] = 0.0
		tooltips[phase] = "%s：未开始" % str(STAGE_TEXT.get(phase, phase))
	return {"values": values, "tooltips": tooltips, "seen": {}}


func _stage_state_for(path: String) -> Dictionary:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty():
		return {}
	var state: Variant = info.get("stage_state", null)
	if typeof(state) != TYPE_DICTIONARY:
		state = _new_stage_state()
		info["stage_state"] = state
	return state


func _reset_job_stage_state(path: String) -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty():
		return
	info["stage_state"] = _new_stage_state()


func _complete_job_stage_state(path: String) -> void:
	var state := _stage_state_for(path)
	if state.is_empty():
		return
	var values: Dictionary = state["values"]
	var tooltips: Dictionary = state["tooltips"]
	var seen: Dictionary = state["seen"]
	for phase in STAGE_ORDER:
		var name := str(phase)
		var label := str(STAGE_TEXT.get(name, name))
		if bool(seen.get(name, false)):
			values[name] = 100.0
			tooltips[name] = "%s：已完成" % label
		else:
			values[name] = 0.0
			tooltips[name] = "%s：未运行" % label
	seen.clear()


func _display_stage_path() -> String:
	if not _selected_path.is_empty() and _files.has(_selected_path):
		return _selected_path
	if not _follow_path.is_empty() and _files.has(_follow_path):
		return _follow_path
	return ""


func _refresh_stage_display() -> void:
	var displayed := _display_stage_path()
	_progress_path = displayed
	var state: Dictionary = {}
	if not displayed.is_empty():
		state = _stage_state_for(displayed)
	var values: Dictionary = state.get("values", {})
	var tooltips: Dictionary = state.get("tooltips", {})
	for phase in STAGE_ORDER:
		var name := str(phase)
		var label := str(STAGE_TEXT.get(name, name))
		_set_stage_bar(
				name,
				float(values.get(name, 0.0)),
				str(tooltips.get(name, "%s：未开始" % label)))


func _on_table_item_selected(item: TreeTableItem) -> void:
	var path := ""
	if item != null and typeof(item.get_metadata()) == TYPE_STRING:
		path = str(item.get_metadata())
	if not _files.has(path):
		path = ""
	_selected_path = path
	_refresh_stage_display()


func _show_stage_progress(
		path: String, phase: String, phase_percent: float, message: String) -> void:
	var current := STAGE_ORDER.find(phase)
	if current < 0:
		return
	var state := _stage_state_for(path)
	if state.is_empty():
		return
	var values: Dictionary = state["values"]
	var tooltips: Dictionary = state["tooltips"]
	var seen: Dictionary = state["seen"]
	for index in range(STAGE_ORDER.size()):
		var name := str(STAGE_ORDER[index])
		var label := str(STAGE_TEXT.get(name, name))
		if index < current:
			seen[name] = true
			values[name] = 100.0
			tooltips[name] = "%s：已完成" % label
		elif index == current:
			seen[name] = true
			var value := clampf(phase_percent, 0.0, 100.0)
			var tip := message if not message.is_empty() else "%s：%d%%" % [
					label, int(round(value))]
			values[name] = value
			tooltips[name] = tip
		else:
			values[name] = 0.0
			tooltips[name] = "%s：未开始" % label
	# Keep the unselected fallback on the latest stage-relevant update without
	# disturbing the bars while another row is selected.
	_follow_path = path
	if _selected_path.is_empty() or _selected_path == path:
		_refresh_stage_display()


func _mark_job_queued(path: String) -> void:
	_reset_job_stage_state(path)
	if _selected_path == path:
		_refresh_stage_display()
	elif _selected_path.is_empty() and (_follow_path.is_empty() or _follow_path == path):
		_follow_path = path
		_refresh_stage_display()


func _set_row_actions(path: String) -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty():
		return
	var item: TreeTableItem = info["item"]
	var active := bool(info["active"])
	var status := str(info["status"])
	var can_start := not active
	var can_stop := active
	var start_text := "开始"
	var start_tip := "开始处理这个文件夹"
	if status == JntProto.STATUS_DONE:
		start_text = "重跑"
		start_tip = "重新处理这个文件夹（会复用尚未失效的缓存）"
	elif status in [JntProto.STATUS_ERROR, JntProto.STATUS_CANCELLED, JntProto.STATUS_DISCONNECTED]:
		start_text = "重试"
		start_tip = "重新处理这个文件夹"
	if active:
		start_tip = "正在处理中；先等待完成或点击「停止」"
	var output_dir := str(info.get("output_dir", ""))
	var can_open := (
		not output_dir.is_empty() and DirAccess.dir_exists_absolute(output_dir)
	)
	_table.set_item_actions(item, COL_ACTION, [
		{
			"text": start_text,
			"action": "start",
			"variation": ActionButton.variation_for(ActionButton.Role.CELL_SUCCESS),
			"disabled": not can_start,
			"tooltip": start_tip,
		},
		{
			"text": "停止",
			"action": "stop",
			"variation": ActionButton.variation_for(ActionButton.Role.CELL_DANGER),
			"disabled": not can_stop,
			"tooltip": "终止当前任务（会结束整个处理进程树）",
		},
		{
			"text": "打开目录",
			"action": "open_output",
			"variation": ActionButton.variation_for(ActionButton.Role.CELL),
			"disabled": not can_open,
			"tooltip": (
				"在文件管理器中打开输出文件夹"
				if can_open
				else "输出文件夹尚不存在（任务完成后可直接打开）"
			),
		},
		{
			"text": "删除",
			"action": "remove",
			"variation": ActionButton.variation_for(ActionButton.Role.CELL),
			"tooltip": "从列表移除并停止任务" if active else "从列表移除（不会删除任何文件）",
		},
	])


func _on_row_action(uid: int, _col: int, action: String) -> void:
	var item := _table.get_item_by_uid(uid)
	if item == null or typeof(item.get_metadata()) != TYPE_STRING:
		return
	var path := str(item.get_metadata())
	if path.is_empty():
		return
	match action:
		"start":
			_start_file(path)
		"stop":
			_stop_file(path)
		"open_output":
			_open_output_dir(path)
		"remove":
			_remove_file(path)


func _start_file(path: String) -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty() or bool(info["active"]):
		return
	if not NetClient.is_authenticated():
		_append_log("system", "ERROR", "后端尚未连接，无法开始：%s" % path.get_file())
		return
	info["active"] = true
	info["percent"] = 0.0
	info["progress_message"] = "正在排队"
	_set_status(path, JntProto.STATUS_QUEUED)
	_set_progress(path, 0.0, "正在排队")
	_mark_job_queued(path)
	_set_row_actions(path)
	_refresh_buttons()
	NetClient.send_command(JntProto.CMD_JOB_START, {
		"path": path,
		"force_ocr": _choice_value(_ocr_mode_combo) == OCR_MODE_REDO,
		"parse_only": _choice_value(_run_mode_combo) == RUN_MODE_PARSE,
		"continue_on_page_error": _chk_continue.button_pressed,
		"reuse_ocr": false,
		"translate_only": _choice_value(_run_mode_combo) == RUN_MODE_TRANSLATE,
		"export_only": _choice_value(_run_mode_combo) == RUN_MODE_EXPORT,
	})


func _stop_file(path: String) -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty() or not bool(info["active"]):
		return
	if not NetClient.is_authenticated():
		_append_log("system", "ERROR", "后端尚未连接，无法停止：%s" % path.get_file())
		return
	NetClient.send_command(JntProto.CMD_JOB_STOP, {"path": path})
	_append_log(path, "INFO", "已请求停止")


func _open_output_dir(path: String) -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty():
		return
	var output_dir := str(info.get("output_dir", ""))
	if output_dir.is_empty() or not DirAccess.dir_exists_absolute(output_dir):
		_append_log("system", "WARN", "输出文件夹不存在：%s" % output_dir)
		return
	var err := OS.shell_show_in_file_manager(output_dir, true)
	if err != OK:
		err = OS.shell_open(output_dir)
	if err != OK:
		_append_log("system", "ERROR", "无法打开输出文件夹：%s" % output_dir)


func _remove_file(path: String) -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty():
		return
	if bool(info["active"]) and NetClient.is_authenticated():
		NetClient.send_command(JntProto.CMD_JOB_STOP, {"path": path})
	var item: TreeTableItem = info["item"]
	item.remove()
	_files.erase(path)
	if _selected_path == path:
		_selected_path = ""
	if _follow_path == path:
		_follow_path = ""
	_refresh_stage_display()
	_refresh_buttons()
	_refresh_summary()


func _startable_paths() -> PackedStringArray:
	var out := PackedStringArray()
	for path in _files.keys():
		var info: Dictionary = _files[path]
		if not bool(info["active"]) and str(info["status"]) != JntProto.STATUS_DONE:
			out.append(str(path))
	return out


func _on_start_all() -> void:
	if not NetClient.is_authenticated():
		_append_log("system", "ERROR", "后端尚未连接，无法开始任务")
		return
	for path in _startable_paths():
		_start_file(path)


func _on_stop_all() -> void:
	if not NetClient.is_authenticated():
		_append_log("system", "ERROR", "后端尚未连接，无法停止任务")
		return
	NetClient.send_command(JntProto.CMD_JOB_STOP_ALL, {})
	for path in _files.keys():
		var info: Dictionary = _files[path]
		if bool(info["active"]):
			_set_status(str(path), JntProto.STATUS_CANCELLED)
	_append_log("system", "INFO", "已请求停止全部任务")


func _on_clear_all() -> void:
	if NetClient.is_authenticated():
		NetClient.send_command(JntProto.CMD_JOB_STOP_ALL, {})
	for path in _files.keys():
		var info: Dictionary = _files[path]
		var item: TreeTableItem = info["item"]
		item.remove()
	_files.clear()
	_selected_path = ""
	_follow_path = ""
	_refresh_stage_display()
	_clear_log()
	_refresh_buttons()
	_refresh_summary()
	_append_log("system", "INFO", "已清空文件夹队列并停止全部任务")


# ================================================================ 后端事件

func _on_backend_message(payload: Variant) -> void:
	if typeof(payload) != TYPE_DICTIONARY:
		return
	var msg: Dictionary = payload
	match str(msg.get("type", "")):
		JntProto.MSG_JOB_STATUS:
			_on_job_status(str(msg.get("path", "")), str(msg.get("status", "")))
		JntProto.MSG_JOB_PROGRESS:
			_on_job_progress(
					str(msg.get("path", "")),
					float(msg.get("percent", 0.0)),
					str(msg.get("message", "")),
					str(msg.get("phase", "")),
					float(msg.get("phase_percent", 0.0)))
		JntProto.MSG_LOG:
			_append_log(
					str(msg.get("path", "")),
					str(msg.get("level", "INFO")),
					str(msg.get("line", "")))
		JntProto.MSG_JOB_FINISHED:
			_on_job_finished(
					str(msg.get("path", "")),
					bool(msg.get("ok", false)),
					bool(msg.get("cancelled", false)),
					str(msg.get("output_dir", "")))
		JntProto.MSG_ERROR:
			_append_log("system", "ERROR", str(msg.get("message", "")))


func _on_job_status(path: String, status: String) -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty() or status.is_empty():
		return
	if JntProto.is_active_status(status):
		# 可能是本窗口或另一个窗口发起的任务；收到排队/阶段通知就说明它确实在队列里。
		if not bool(info["active"]):
			info["active"] = true
			_set_row_actions(path)
			_refresh_buttons()
	if status == JntProto.STATUS_QUEUED:
		_set_progress(path, 0.0, "正在排队")
		_mark_job_queued(path)
	_set_status(path, status)


func _on_job_progress(
		path: String, percent: float, message: String,
		phase: String = "", phase_percent: float = 0.0) -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty():
		return
	_set_progress(path, percent, message)
	if not phase.is_empty():
		_show_stage_progress(path, phase, phase_percent, message)


func _on_job_finished(path: String, ok: bool, cancelled: bool, output_dir: String) -> void:
	var info: Dictionary = _files.get(path, {})
	if info.is_empty():
		return
	info["active"] = false
	if not output_dir.is_empty():
		info["output_dir"] = output_dir
	if cancelled:
		_reset_job_stage_state(path)
		_set_status(path, JntProto.STATUS_CANCELLED)
	elif ok:
		_complete_job_stage_state(path)
		_set_progress(path, 100.0, "处理完成")
		_set_status(path, JntProto.STATUS_DONE)
		if not output_dir.is_empty():
			var item: TreeTableItem = info["item"]
			item.set_cell_tooltip(COL_PROGRESS, "输出文件夹：%s" % output_dir)
	else:
		_reset_job_stage_state(path)
		_set_status(path, JntProto.STATUS_ERROR)
	if _selected_path == path or (_selected_path.is_empty() and _follow_path == path):
		_refresh_stage_display()
	_set_row_actions(path)
	_refresh_buttons()
	_refresh_summary()


func _on_backend_disconnected() -> void:
	var reset := 0
	for path in _files.keys():
		var info: Dictionary = _files[path]
		if not bool(info["active"]):
			continue
		info["active"] = false
		_reset_job_stage_state(str(path))
		_set_status(str(path), JntProto.STATUS_DISCONNECTED)
		_set_row_actions(str(path))
		reset += 1
	if reset > 0:
		_refresh_buttons()
		_refresh_summary()
		_append_log("system", "WARNING",
				"与后端的连接断开；%d 个进行中的任务已标记为「连接中断」，重连后可重试" % reset)
	else:
		_append_log("system", "WARNING", "与后端的连接断开；正在等待自动重连")
	_refresh_stage_display()


# ================================================================ 日志

func _append_log(path: String, level: String, line: String) -> void:
	if line.is_empty():
		return
	var source := ""
	if path != "system" and not path.is_empty():
		source = path.get_file()
	_log.append(line, JntProto.log_level_name(level), source)


func _clear_log() -> void:
	_log.clear()


func append_external_log(level: String, text: String) -> void:
	_append_log("system", level, text)


## 应用退出时通知后端停止所有任务（后端还会由 stdin watchdog 兜底收掉 worker）。
func shutdown() -> void:
	if NetClient.is_authenticated():
		NetClient.send_command(JntProto.CMD_JOB_STOP_ALL, {})


# ================================================================ 刷新

func _refresh_buttons() -> void:
	var total := _files.size()
	var active := 0
	for info in _files.values():
		if bool(info["active"]):
			active += 1
	_btn_start_all.disabled = _startable_paths().is_empty()
	_btn_stop_all.disabled = active == 0
	_btn_clear_all.disabled = total == 0


func _refresh_summary() -> void:
	var total := _files.size()
	if total == 0:
		_summary.text = "还没有文件夹"
		return
	var idle := 0
	var active := 0
	var done := 0
	var failed := 0
	var cancelled := 0
	var disconnected := 0
	for info in _files.values():
		var status := str(info["status"])
		if status == JntProto.STATUS_IDLE:
			idle += 1
		elif JntProto.is_active_status(status):
			active += 1
		elif status == JntProto.STATUS_DONE:
			done += 1
		elif status == JntProto.STATUS_ERROR:
			failed += 1
		elif status == JntProto.STATUS_CANCELLED:
			cancelled += 1
		elif status == JntProto.STATUS_DISCONNECTED:
			disconnected += 1
	var parts := PackedStringArray()
	if active > 0:
		parts.append("进行中 %d" % active)
	if idle > 0:
		parts.append("未开始 %d" % idle)
	if done > 0:
		parts.append("完成 %d" % done)
	if failed > 0:
		parts.append("失败 %d" % failed)
	if cancelled > 0:
		parts.append("已取消 %d" % cancelled)
	if disconnected > 0:
		parts.append("连接中断 %d" % disconnected)
	_summary.text = "共 %d 个文件夹 · %s" % [total, " · ".join(parts)]
