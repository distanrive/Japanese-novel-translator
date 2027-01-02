class_name ConfigPage
extends PageFrame
## 配置页：经后端读写 config.json。
##
## API Key 走单独的保存/清除命令，由后端用 Windows DPAPI 加密保存；
## 前端只显示「是否已保存 / 是否能解密」，永远拿不到明文。

const MODEL_ITEMS := ["deepseek-flash", "deepseek-v4-pro"]
const MODEL_CUSTOM := "自定义…"
const MODEL_MAX_TOTAL_CONCURRENCY := {
	"deepseek-flash": 2000,
	"deepseek-v4-pro": 400,
}
const DEFAULT_MAX_TOTAL_CONCURRENCY := 256
const DEFAULT_PROVIDER_ID := "deepseek"
const DEFAULT_PROTOCOL_ID := "openai_chat"
const DEFAULT_PROVIDER_LABEL := "DeepSeek"
const DEFAULT_PROTOCOL_LABEL := "OpenAI Chat Completions"
const DEEPSEEK_BASE_URL := "https://api.deepseek.com"
const REASONING_ITEMS := [
	{"label": "关闭思考", "value": "off"},
	{"label": "低（low）", "value": "low"},
	{"label": "高（high）", "value": "high"},
	{"label": "最高（max）", "value": "max"},
]
const MERGE_SOURCE_ITEMS := [
	{"label": "与主翻译 API 相同", "value": "translation"},
	{"label": "使用第二模型", "value": "secondary"},
]
var _provider_combo: OptionButton
var _protocol_combo: OptionButton
var _key_edit: LineEdit
var _key_hint: StatusText
var _key_save_button: Button
var _key_clear_button: Button
var _model_combo: OptionButton
var _model_custom: LineEdit
var _test_button: Button
var _models_button: Button
var _result_label: StatusText
var _temp_spin: SpinBox
var _max_tokens_spin: SpinBox
var _max_concurrency_spin: SpinBox
var _timeout_spin: SpinBox
var _retries_spin: SpinBox
var _max_retry_wait_spin: SpinBox
var _reasoning_combo: OptionButton
var _reasoning_budget_spin: SpinBox
var _reasoning_hint: Label

var _hint_cover_edit: LineEdit
var _hint_illustration_edit: LineEdit
var _hint_toc_edit: LineEdit
var _hint_copyright_edit: LineEdit
var _hint_blank_edit: LineEdit
var _hint_reset_button: Button

var _max_source_spin: SpinBox
var _max_blocks_spin: SpinBox
var _translation_concurrency_spin: SpinBox
var _ocr_lanes_spin: SpinBox
var _glossary_edit: LineEdit
var _series_glossary_edit: LineEdit
var _prompt_edit: LineEdit
var _style_notes_edit: LineEdit
var _extract_glossary_check: CheckBox
var _generate_glossary_check: CheckBox
var _log_keep_spin: SpinBox
var _context_paragraphs_spin: SpinBox

var _merge_enabled_check: CheckBox
var _merge_source_combo: OptionButton
var _merge_provider_combo: OptionButton
var _merge_protocol_combo: OptionButton
var _merge_base_url_edit: LineEdit
var _merge_model_edit: LineEdit
var _merge_key_edit: LineEdit
var _merge_key_save_button: Button
var _merge_reasoning_combo: OptionButton
var _merge_budget_spin: SpinBox
var _merge_batch_spin: SpinBox
var _merge_concurrency_spin: SpinBox
var _merge_hint: Label

var _restore_button: Button
var _save_button: Button
var _status: StatusText
var _dirty_label: StatusText
var _config_error_label: StatusText
var _recover_button: Button

var _connected := false
var _pending_kind := ""          # get / save / restore / key_save / key_clear / api_test / api_list
var _pending_id := 0
var _pending_provider := ""
var _has_stored_key := false
var _key_ok := true
var _env_key := false
var _key_msg := ""
var _env_var := ""
var _saved_provider_id := DEFAULT_PROVIDER_ID
var _providers: Array = []
var _protocols: Array = []
var _stored_key_states: Dictionary = {}
var _env_key_providers: Array = []
var _has_key_state_map := false
var _has_env_provider_map := false
var _fetched_models: Dictionary = {}
var _api_base_url := DEEPSEEK_BASE_URL
var _loading := false
var _save_includes_key := false
var _loaded_state: Dictionary = {}
var _submitted_state: Dictionary = {}
var _default_hint_tokens: Dictionary = {}
var _ocr_env_status: StatusText
var _ocr_env_detail: StatusText
var _refresh_ocr_button: ActionButton
var _prepare_ocr_button: ActionButton
var _key_actions_row: HBoxContainer
var _hint_actions_grid: ActionButtonGrid
var _ocr_actions_row: HBoxContainer
var _footer_actions_row: HBoxContainer
var _recover_actions_grid: ActionButtonGrid
var _env_loading := false
var _model_loading := false
var _env_request_id := 0
var _model_request_id := 0


func _init() -> void:
	_build_ui()


func _ready() -> void:
	NetClient.data_received.connect(_on_backend_message)
	NetClient.authenticated.connect(_on_connected)
	NetClient.disconnected.connect(_on_disconnected)
	visibility_changed.connect(_on_visibility_changed)
	_connected = NetClient.is_authenticated()
	_update_key_hint()
	_update_buttons()
	_request_config()
	_request_ocr_environment()


# ================================================================ 界面

func _build_ui() -> void:
	var scroll := ScrollContainer.new()
	scroll.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	scroll.size_flags_vertical = Control.SIZE_EXPAND_FILL
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	# RESERVE 在内容不需要滚动时也保留滚动条槽位，避免居中列与底栏左右跳动。
	scroll.vertical_scroll_mode = ScrollContainer.SCROLL_MODE_RESERVE
	scroll.follow_focus = true
	scroll.set_meta("config_scroll", true)
	add_child(scroll)

	var root := VBoxContainer.new()
	root.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	root.add_theme_constant_override("separation", ThemePalette.FORM_ROOT_GAP)
	root.set_meta("config_content", true)
	scroll.add_child(root)

	var title := Label.new()
	title.text = "配置"
	title.theme_type_variation = "PageTitle"
	title.set_meta("config_title", true)
	root.add_child(title)

	var sub := Label.new()
	sub.text = "所有配置经后端读写；保存后对之后开始的任务生效。API Key 使用 Windows DPAPI 加密保存，前端不会读取明文。"
	sub.theme_type_variation = "Subtitle"
	sub.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	root.add_child(sub)

	_config_error_label = StatusText.new(false, "", "error")
	_config_error_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_config_error_label.visible = false
	root.add_child(_config_error_label)
	_recover_button = ActionButton.new(
			"备份并恢复默认配置", ActionButton.Role.TERTIARY)
	_recover_button.visible = false
	_recover_button.tooltip_text = "仅在你明确确认后才把损坏的配置文件备份并写入默认值"
	_recover_button.pressed.connect(_on_recover_config)
	_recover_actions_grid = ActionButtonGrid.new()
	_recover_actions_grid.set_meta("config_actions", "recover")
	_recover_actions_grid.add_child(_recover_button)
	root.add_child(_recover_actions_grid)

	root.add_child(_build_api_group())
	root.add_child(_build_filename_hints_group())
	root.add_child(_build_ocr_group())
	root.add_child(_build_translation_group())
	root.add_child(_build_paragraph_merge_group())
	_wire_dirty_tracking()

	# 保存栏固定在滚动区域之外，不随前面的长表单滚走。
	var footer := PanelContainer.new()
	footer.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	footer.set_meta("config_footer", true)
	add_child(footer)

	_footer_actions_row = HBoxContainer.new()
	_footer_actions_row.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_footer_actions_row.add_theme_constant_override("separation", ThemePalette.SEP_BOX)
	_footer_actions_row.set_meta("config_footer_actions", true)
	footer.add_child(_footer_actions_row)

	# 左侧状态区同时保留“未保存修改”常驻标记与临时操作结果。
	# 状态区吃掉剩余宽度，右侧“恢复默认设置/保存配置”按内容宽度靠右排列。
	var footer_status := HBoxContainer.new()
	footer_status.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	footer_status.add_theme_constant_override("separation", ThemePalette.SEP_BOX)
	footer_status.set_meta("config_footer_status_area", true)
	_footer_actions_row.add_child(footer_status)

	_dirty_label = StatusText.new(true, "", "idle")
	_dirty_label.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	_dirty_label.autowrap_mode = TextServer.AUTOWRAP_OFF
	_dirty_label.set_meta("config_dirty", true)
	footer_status.add_child(_dirty_label)

	# 状态文字单行省略并保留 tooltip；与左侧未保存标记共用底栏状态区。
	_status = StatusText.new(true)
	_status.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	_status.autowrap_mode = TextServer.AUTOWRAP_OFF
	_status.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	_status.clip_text = true
	_status.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_status.set_meta("config_footer_status", true)
	_set_status("", "idle")
	footer_status.add_child(_status)

	_restore_button = ActionButton.new(
			"恢复默认设置", ActionButton.Role.TERTIARY, ActionButton.SizePreset.FOOTER)
	_restore_button.tooltip_text = "恢复为后端默认配置（已保存的 API Key 保留）"
	_restore_button.set_meta("config_action", "restore")
	_restore_button.pressed.connect(_on_restore)
	_footer_actions_row.add_child(_restore_button)

	_save_button = ActionButton.new(
			"保存配置", ActionButton.Role.PRIMARY, ActionButton.SizePreset.FOOTER)
	_save_button.tooltip_text = "保存当前配置；如果 API Key 输入框非空，也会一并加密保存"
	_save_button.set_meta("config_action", "save")
	_save_button.pressed.connect(_on_save)
	_footer_actions_row.add_child(_save_button)
	_refresh_dirty_indicator()


func _build_api_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "API 设置"
	group.set_meta("config_card", "api")
	var box := _rows(group)

	# 供应商与协议并排在顶部。目录未到时先显示内置默认项，避免出现空白下拉框；
	# 标准供应商的接口地址由供应商目录自动提供，界面不再提供手动地址框。
	_provider_combo = OptionButton.new()
	_provider_combo.add_item(DEFAULT_PROVIDER_LABEL)
	_provider_combo.set_item_metadata(0, DEFAULT_PROVIDER_ID)
	_provider_combo.disabled = true
	_provider_combo.item_selected.connect(_on_provider_selected)
	_protocol_combo = OptionButton.new()
	_protocol_combo.add_item(DEFAULT_PROTOCOL_LABEL)
	_protocol_combo.set_item_metadata(0, DEFAULT_PROTOCOL_ID)
	_protocol_combo.disabled = true
	_protocol_combo.item_selected.connect(_on_protocol_selected)
	var access_grid := _form_grid("api_access")
	_add_form_field(access_grid, "API 供应商", _provider_combo,
			"当前版本仅支持 DeepSeek 官方 API；此处固定为 DeepSeek。", 4)
	_add_form_field(access_grid, "API 协议", _protocol_combo,
			"当前版本固定使用 DeepSeek 官方 OpenAI 兼容 Chat Completions 接口。", 4)
	box.add_child(access_grid)
	box.add_child(_note_label(
		"当前仅使用 DeepSeek 官方 API（OpenAI 兼容 Chat Completions）；"
		+ "接口地址由供应商目录自动提供，无需手动填写。"
		+ "模型仅限 deepseek-flash / deepseek-v4-pro；"
		+ "联网查询仅使用 DeepSeek Search/Fetch API，并限定日文与中文维基百科。"))

	# API Key：输入框留空不清除已保存的 Key，清除必须点单独按钮并确认。
	# 保存/清除按钮紧邻 Key 输入框右侧，作为同一行的连续控件，不再单独占网格。
	_key_edit = LineEdit.new()
	_key_edit.secret = true
	_key_edit.placeholder_text = "输入 DeepSeek API Key"
	_key_edit.custom_minimum_size.x = ThemePalette.FORM_TEXT_MIN_W
	_key_edit.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	_key_edit.text_submitted.connect(func(_text: String): _on_save_key())
	_prepare_field_control(_key_edit)
	_key_save_button = ActionButton.new("保存密钥", ActionButton.Role.PRIMARY)
	_key_save_button.set_meta("config_action", "save_key")
	_key_save_button.tooltip_text = "用 DPAPI 加密后写入 config.json；明文不会回传"
	_key_save_button.pressed.connect(_on_save_key)
	_key_clear_button = ActionButton.new("清除已保存密钥", ActionButton.Role.TERTIARY)
	_key_clear_button.visible = false
	_key_clear_button.set_meta("config_action", "clear_key")
	_key_clear_button.pressed.connect(_on_clear_key)
	_key_actions_row = HBoxContainer.new()
	_key_actions_row.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	_key_actions_row.add_theme_constant_override("separation", ThemePalette.FORM_FIELD_GAP)
	_key_actions_row.set_meta("config_actions", "api_key")
	_key_actions_row.add_child(_key_edit)
	_key_actions_row.add_child(_key_save_button)
	_key_actions_row.add_child(_key_clear_button)

	var key_grid := _form_grid("api_key")
	_add_form_field(key_grid, "API Key", _key_actions_row,
			"API Key 只通过本机后端以 Windows DPAPI 加密保存；留空不会改动已保存的密钥。", 4)
	box.add_child(key_grid)

	_key_hint = StatusText.new(true)
	_key_hint.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_key_hint.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_key_hint.set_meta("config_note", true)
	box.add_child(_key_hint)

	# 模型、思考强度、获取模型、测试连接共用同一行，各自占 3 栏。
	# 操作按钮用空的标签占位对齐到输入控件的顶边。
	_model_combo = OptionButton.new()
	_prepare_field_control(_model_combo)
	_model_combo.item_selected.connect(_on_model_selected)
	_model_combo.set_meta("config_field", "模型")
	var model_control := VBoxContainer.new()
	model_control.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	model_control.add_theme_constant_override("separation", ThemePalette.FORM_NOTE_GAP)
	model_control.add_child(_model_combo)
	_model_custom = LineEdit.new()
	_model_custom.placeholder_text = "自定义模型名"
	_model_custom.custom_minimum_size.x = ThemePalette.FORM_TEXT_MIN_W
	_prepare_field_control(_model_custom)
	_model_custom.set_meta("config_field", "模型")
	_model_custom.visible = false
	model_control.add_child(_model_custom)
	_setup_model_combo(str(MODEL_ITEMS[0]))

	_reasoning_combo = OptionButton.new()
	_fill_reasoning_combo(_reasoning_combo)
	_select_combo_metadata(_reasoning_combo, "max")
	_reasoning_budget_spin = _spin(0, 0, 1)
	_reasoning_budget_spin.visible = false

	_models_button = ActionButton.new("获取模型", ActionButton.Role.SECONDARY)
	_models_button.set_meta("config_action", "list_models")
	_models_button.tooltip_text = "按当前供应商的标准接口读取模型列表并填入模型下拉框；失败时仍可手动输入模型名"
	_models_button.pressed.connect(_on_list_models)
	_test_button = ActionButton.new("测试连接", ActionButton.Role.SECONDARY)
	_test_button.set_meta("config_action", "test_connection")
	_test_button.tooltip_text = "用当前供应商的标准接口、模型和输入的 Key 发送最小请求；不保存配置、不启动任务"
	_test_button.pressed.connect(_on_test_connection)

	var model_grid := _form_grid("api_model")
	_add_form_field(model_grid, "模型", model_control,
			"主翻译和自动术语表使用同一个 DeepSeek 模型；可手动输入自定义模型名。", 3)
	_add_form_field(model_grid, "思考强度", _reasoning_combo,
			"DeepSeek 官方参数：thinking 开关 + reasoning_effort（low/high/max）。"
			+ "本程序默认开启思考并使用 max；关闭思考时才会使用温度采样。", 3)
	_add_form_field(model_grid, "", _models_button, "", 2)
	_add_form_field(model_grid, "", _test_button, "", 2)
	box.add_child(model_grid)

	_reasoning_hint = _note_label(
		"本程序默认使用 reasoning_effort=max（DeepSeek 文档的服务端默认是 high）；"
		+ "可选 low / high / max。"
		+ "关闭思考时发送 thinking.type=disabled，此时温度才生效。")
	box.add_child(_reasoning_hint)

	_result_label = StatusText.new(false, "", "idle")
	_result_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_result_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_result_label.set_meta("config_result", true)
	box.add_child(_result_label)

	_temp_spin = _spin(0.0, 2.0, 0.05)
	_max_tokens_spin = _spin(256, 65536, 256)
	_max_concurrency_spin = _spin(
			1, float(MODEL_MAX_TOTAL_CONCURRENCY["deepseek-flash"]), 1)
	_timeout_spin = _spin(15, 3600, 15)
	_retries_spin = _spin(0, 10, 1)
	_max_retry_wait_spin = _spin(0, 3600, 5)
	var params_grid := _form_grid("api_params")
	_add_metric_field(params_grid, "总最大并发数", _max_concurrency_spin,
				"所有书本、所有 API 阶段合计同时在途的请求上限。默认 256；"
				+ "deepseek-flash 最大 2000，deepseek-v4-pro 最大 400；"
				+ "必须严格大于翻译并发数和合并并发数。", 3)
	_add_metric_field(params_grid, "温度", _temp_spin,
			"翻译采样温度（0–2）。思考模式（默认）下 DeepSeek 会忽略该参数；仅在关闭思考时生效。", 3)
	_add_metric_field(params_grid, "最大输出", _max_tokens_spin,
			"单次翻译请求的最大输出 tokens。", 3)
	_add_metric_field(params_grid, "超时（秒）", _timeout_spin,
			"单次翻译请求的超时时间。", 3)
	_add_metric_field(params_grid, "重试次数", _retries_spin,
			"API 失败或译文校验未通过时的最大重试次数。", 3)
	_add_metric_field(params_grid, "最大重试等待（秒）", _max_retry_wait_spin,
			"Retry-After 与重试退避的等待上限（秒，0–3600）；超过上限的等待会被截断。", 3)
	box.add_child(params_grid)
	return group


func _build_filename_hints_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "文件名过滤词库"
	group.set_meta("config_card", "filename_hints")
	var box := _rows(group)

	var guide := _note_label("")
	guide.text = "按文件名（不含扩展名，不区分大小写）判定页面类型；每类词条用逗号分隔。"
	guide.text += "含 * 或 ? 时对整个文件名做通配匹配（* 匹配任意字符序列，? 匹配单个字符；用 *词条* 可做子串匹配）；否则英文/数字按整词、日文/中文按子串匹配。"
	guide.text += "命中后：封面/插图作为图片页不送 OCR；目录/版权/空白跳过不输出。"
	guide.text += "修改保存后，下次运行只重新判定受影响页面，其余 OCR 缓存保留。"
	box.add_child(guide)

	_hint_cover_edit = LineEdit.new()
	_hint_cover_edit.placeholder_text = "以逗号分隔，例如 *cover*, hyoushi, 表紙"
	box.add_child(_field("封面词条", _hint_cover_edit,
			"判定为 cover 图片页（不 OCR、不翻译，按页序输出为图片）。对应 filename_hints.cover。"))

	_hint_illustration_edit = LineEdit.new()
	_hint_illustration_edit.placeholder_text = "以逗号分隔，例如 *fmatter*, illust, colour"
	box.add_child(_field("插图词条", _hint_illustration_edit,
			"判定为 illustration 图片页。对应 filename_hints.illustration。"))

	_hint_toc_edit = LineEdit.new()
	_hint_toc_edit.placeholder_text = "以逗号分隔，例如 toc, contents, 目次"
	box.add_child(_field("目录词条", _hint_toc_edit,
			"判定为 toc 跳过页（不 OCR、不输出）。对应 filename_hints.toc。"))

	_hint_copyright_edit = LineEdit.new()
	_hint_copyright_edit.placeholder_text = "以逗号分隔，例如 copyright, colophon, 奥付"
	box.add_child(_field("版权词条", _hint_copyright_edit,
			"判定为 copyright 跳过页（不 OCR、不输出）。对应 filename_hints.copyright。"))

	_hint_blank_edit = LineEdit.new()
	_hint_blank_edit.placeholder_text = "以逗号分隔，例如 blank, 白紙, 白纸"
	box.add_child(_field("空白/跳过词条", _hint_blank_edit,
			"判定为 blank 空白页（不 OCR、不输出）。对应 filename_hints.blank。"))

	_hint_actions_grid = ActionButtonGrid.new()
	_hint_actions_grid.set_meta("config_actions", "filename_hints")
	_hint_reset_button = ActionButton.new("恢复默认词库", ActionButton.Role.TERTIARY)
	_hint_reset_button.set_meta("config_action", "reset_hint_tokens")
	_hint_reset_button.tooltip_text = "把以上词条填回内置默认值；只改表单，仍需点击「保存配置」才生效"
	_hint_reset_button.pressed.connect(_on_reset_hint_tokens)
	_hint_actions_grid.add_child(_hint_reset_button)
	box.add_child(_hint_actions_grid)
	return group


func _build_ocr_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "OCR 设置"
	group.set_meta("config_card", "ocr")
	var box := _rows(group)

	var backend_label := Label.new()
	backend_label.text = "NDLOCR-Lite 检测 + 48px 识别（本地，默认）"
	_ocr_lanes_spin = _spin(1, 2, 1)
	var engine_grid := _form_grid("ocr_engine")
	_add_form_field(engine_grid, "识别引擎", backend_label,
			"用 NDLOCR-Lite 定位文本行，再用 48px 识别模型逐行识别；保留竖排引号/标点并提高汉字准确率，不调用收费 OCR API。", 6)
	_add_metric_field(engine_grid, "OCR 流水线 lane 数", _ocr_lanes_spin,
			"同一本书允许同时在途的 OCR 页面 lane 数（1–2，默认 1）。"
			+ "始终只有一个 OCR 进程、一套模型和缓存；1=逐页串行，"
			+ "2=一页检测/预处理时另一页识别，实测可缩短 OCR 阶段约 14%。"
			+ "GPU OCR 推荐至少 4 GB 显存；lane=2 要求至少 6 GB 显存。", 3)
	box.add_child(engine_grid)
	var note := _note_label(
		"NDLOCR-Lite 检测 + 48px 识别使用独立本地环境（检测为 CPU/ONNX，识别默认自动选择 GPU，"
		+ "不可用时回退 CPU），首次使用请在下方查看状态并点击“准备 OCR 环境与模型”。")
	box.add_child(note)
	box.add_child(HSeparator.new())

	_ocr_env_status = StatusText.new(false, "等待连接后端…", "idle")
	_ocr_env_status.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_ocr_env_status.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_ocr_env_status.set_meta("ocr_environment_status", true)
	box.add_child(_ocr_env_status)

	_ocr_env_detail = StatusText.new(true, "", "idle")
	_ocr_env_detail.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_ocr_env_detail.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_ocr_env_detail.set_meta("ocr_environment_detail", true)
	box.add_child(_ocr_env_detail)

	# 刷新/准备按钮紧邻排列并靠左，不占用单独的 12 栏操作网格。
	_ocr_actions_row = HBoxContainer.new()
	_ocr_actions_row.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_ocr_actions_row.alignment = BoxContainer.ALIGNMENT_BEGIN
	_ocr_actions_row.add_theme_constant_override("separation", ThemePalette.FORM_FIELD_GAP)
	_ocr_actions_row.set_meta("config_actions", "ocr_environment")
	box.add_child(_ocr_actions_row)
	_refresh_ocr_button = ActionButton.new("刷新环境信息", ActionButton.Role.TERTIARY)
	_refresh_ocr_button.set_meta("config_action", "refresh_ocr_environment")
	_refresh_ocr_button.tooltip_text = "重新检测本机 OCR 环境与模型完整性，不保存配置、不启动任务"
	_refresh_ocr_button.pressed.connect(_on_refresh_ocr_environment)
	_ocr_actions_row.add_child(_refresh_ocr_button)
	_prepare_ocr_button = ActionButton.new("准备 OCR 环境与模型", ActionButton.Role.SECONDARY)
	_prepare_ocr_button.set_meta("config_action", "prepare_ocr_environment")
	_prepare_ocr_button.tooltip_text = "创建或修复独立 OCR 环境并校验模型；耗时取决于需要下载的内容"
	_prepare_ocr_button.pressed.connect(_on_prepare_ocr_environment)
	_ocr_actions_row.add_child(_prepare_ocr_button)
	return group


func _build_translation_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "翻译设置"
	group.set_meta("config_card", "translation")
	var box := _rows(group)

	_max_source_spin = _spin(300, 20000, 100)
	_max_blocks_spin = _spin(1, 500, 1)
	_translation_concurrency_spin = _spin(1, 256, 1)
	_context_paragraphs_spin = _spin(0, 500, 5)
	var numeric_grid := _form_grid("translation_numeric")
	_add_metric_field(numeric_grid, "单块最大字符", _max_source_spin,
			"每次翻译请求包含的日文源文本最大字符数。", 3)
	_add_metric_field(numeric_grid, "单块最大段落", _max_blocks_spin,
			"每次翻译请求包含的最大文本块数量。", 3)
	_add_metric_field(numeric_grid, "上下文段落数", _context_paragraphs_spin,
			"从当前分块之前和之后各取最近 N 个完整原文段落作为只读上下文；"
			+ "只给原文，不按字符截断，不翻译也不输出。0=关闭；默认 100。", 3)
	_add_metric_field(numeric_grid, "翻译并发数", _translation_concurrency_spin,
			"同时进行的主翻译分块请求数（1–256，默认 64）。1=串行；"
			+ "实际并发不超过分块总数。不改变提示词、上下文或思考档位；"
			+ "若出现 429 或请求明显变慢，应调低。", 3)
	box.add_child(numeric_grid)
	# 数值参数与下方路径/提示词输入用细分隔线区分，避免两类不同性质的长字段混在一起。
	box.add_child(HSeparator.new())

	_glossary_edit = LineEdit.new()
	_glossary_edit.placeholder_text = "可选：术语表文件路径（留空则不使用）"
	_glossary_edit.custom_minimum_size.x = ThemePalette.FORM_PATH_MIN_W
	var paths_a := _form_grid("translation_paths_a")
	_add_form_field(paths_a, "术语表路径", _glossary_edit,
			"术语表文件路径，留空则不使用。", 6)

	_series_glossary_edit = LineEdit.new()
	_series_glossary_edit.placeholder_text = "可选：系列级术语表（本书术语可覆盖未锁定项）"
	_series_glossary_edit.custom_minimum_size.x = ThemePalette.FORM_PATH_MIN_W
	_add_form_field(paths_a, "系列术语表", _series_glossary_edit,
			"系列级术语表路径；本书术语可覆盖未锁定项。", 6)
	box.add_child(paths_a)
	_generate_glossary_check = _check("自动生成术语表（解析后、翻译前）",
			"解析完成后、翻译开始前，用本地解析的日文正文和仅限日文/中文维基百科的 DeepSeek 检索结果生成术语表，"
			+ "写入 work/generated_glossary.json，并在翻译时自动使用。仅解析、仅导出不执行。"
			+ "手工填写的术语表/系列术语表优先，不会被自动覆盖。")
	box.add_child(_generate_glossary_check)
	_prompt_edit = LineEdit.new()
	_prompt_edit.placeholder_text = "可选：自定义提示词 JSON（留空使用版本化内置提示词）"
	_prompt_edit.custom_minimum_size.x = ThemePalette.FORM_PATH_MIN_W
	_style_notes_edit = LineEdit.new()
	_style_notes_edit.placeholder_text = "可选：翻译说明 / 语气表文本文件（UTF-8）"
	_style_notes_edit.custom_minimum_size.x = ThemePalette.FORM_PATH_MIN_W
	var paths_b := _form_grid("translation_paths_b")
	_add_form_field(paths_b, "自定义提示词", _prompt_edit,
			"自定义提示词 JSON 路径；留空使用版本化内置提示词。", 6)
	_add_form_field(paths_b, "翻译说明/语气表", _style_notes_edit,
			"翻译说明 / 语气表文本文件路径（UTF-8）。", 6)
	box.add_child(paths_b)

	_log_keep_spin = _spin(0, 100, 1)
	var runtime_grid := _form_grid("runtime_log")
	_add_metric_field(runtime_grid, "保留日志份数", _log_keep_spin,
			"运行日志保留的最近份数（含当前 run.log）；0=不保留历史。", 3)
	box.add_child(runtime_grid)
	_extract_glossary_check = _check("提取术语候选（待审）",
			"翻译后额外调用一次模型，把候选写入 glossary_candidates.jsonl；默认关闭，绝不自动改正式术语表。")
	box.add_child(_extract_glossary_check)
	return group


func _build_paragraph_merge_group() -> TitledGroup:
	var group := TitledGroup.new()
	group.title = "段落合并（可选）"
	group.set_meta("config_card", "paragraph_merge")
	var box := _rows(group)

	_merge_enabled_check = _check("启用模型段落合并（仅分组，不改写译文）",
			"翻译后额外调用一次模型，只按 block_id 决定哪些相邻短段属于同一自然段；"
			+ "不会改写或重译正文。默认关闭，关闭时导出与原行为完全一致。")
	box.add_child(_merge_enabled_check)

	_merge_source_combo = OptionButton.new()
	_fill_value_combo(_merge_source_combo, MERGE_SOURCE_ITEMS)
	_merge_source_combo.item_selected.connect(_on_merge_source_changed)
	_merge_reasoning_combo = OptionButton.new()
	_fill_reasoning_combo(_merge_reasoning_combo)
	_merge_reasoning_combo.item_selected.connect(_on_merge_reasoning_changed)
	_select_combo_metadata(_merge_reasoning_combo, "high")
	var merge_options := _form_grid("paragraph_merge_options")
	_add_form_field(merge_options, "合并模型来源", _merge_source_combo,
			"与主翻译 API 相同：沿用 DeepSeek 主模型，合并思考单独设置（默认 high，可改 off/low/high/max）。"
			+ "使用第二模型：必须显式填写 DeepSeek 模型名；不自动选择更便宜的低配模型。", 3)

	# Non-DeepSeek provider/protocol controls are intentionally hidden in
	# 1.6.0.  The controls still exist so the shared save/key helpers stay
	# simple, but only the DeepSeek official endpoint/model list is exposed.
	_merge_provider_combo = OptionButton.new()
	_merge_provider_combo.item_selected.connect(_on_merge_provider_selected)

	_merge_protocol_combo = OptionButton.new()

	_merge_base_url_edit = LineEdit.new()
	_merge_base_url_edit.placeholder_text = "https://api.deepseek.com"
	_merge_base_url_edit.text = "https://api.deepseek.com"

	_merge_model_edit = LineEdit.new()
	_merge_model_edit.placeholder_text = "如 deepseek-v4-pro"
	_merge_model_edit.custom_minimum_size.x = ThemePalette.FORM_TEXT_MIN_W
	_add_form_field(merge_options, "第二模型", _merge_model_edit,
			"第二模型名称，必须是 deepseek-flash 或 deepseek-v4-pro，由你明确填写；"
			+ "程序不会自动选择最低档/轻量模型。", 4)

	var merge_key_control := HBoxContainer.new()
	merge_key_control.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	merge_key_control.add_theme_constant_override("separation", ThemePalette.SEP_BOX)
	_merge_key_edit = LineEdit.new()
	_merge_key_edit.secret = true
	_merge_key_edit.placeholder_text = "可选：输入所选第二模型供应商的 API Key"
	_merge_key_edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	merge_key_control.add_child(_merge_key_edit)
	_merge_key_save_button = ActionButton.new(
			"保存第二模型密钥", ActionButton.Role.PRIMARY)
	_merge_key_save_button.tooltip_text = "用 DPAPI 加密保存到所选第二模型供应商名下；明文不回传、不写入日志"
	_merge_key_save_button.pressed.connect(_on_save_merge_key)
	merge_key_control.add_child(_merge_key_save_button)
	# 第二模型 Key 输入在 DeepSeek-only 模式下隐藏：同一供应商沿用主 Key，
	# 需要独立 Key 时可用 NOVEL_TRANSLATOR_MERGE_API_KEY 环境变量。
	_merge_key_edit.visible = false
	_merge_key_save_button.visible = false

	_add_form_field(merge_options, "合并思考", _merge_reasoning_combo,
			"只控制段落合并调用，独立于主翻译思考设置。默认高（high）；思考 token 计入输出上限，"
			+ "输出上限沿用主翻译的“最大输出 tokens”（默认 65536）。可显式改选 off/low/high/max。", 3)
	box.add_child(merge_options)

	_merge_budget_spin = _spin(0, 0, 1)
	_merge_batch_spin = _spin(1, 200, 1)
	_merge_concurrency_spin = _spin(1, 256, 1)
	var merge_numeric := _form_grid("paragraph_merge_numeric")
	_add_metric_field(merge_numeric, "每批最多段落", _merge_batch_spin,
			"每次请求送去分组的最大文本块数；段落组不会跨批、标题或插图。", 3)
	_add_metric_field(merge_numeric, "合并并发数", _merge_concurrency_spin,
			"同时进行的段落合并批次数（1–256，默认 64）。1=串行；"
			+ "实际并发不超过批次总数；结果仍按原批次顺序拼接，失败批仍回退保留原段落。"
			+ "若出现 429 或请求明显变慢，应调低。", 3)
	box.add_child(merge_numeric)

	_merge_hint = _note_label(
		"与主翻译 API 相同：复用 DeepSeek 模型；合并思考单独设置，默认 high；输出上限沿用主翻译设置。")
	box.add_child(_merge_hint)
	return group


func _stack(separation: int = ThemePalette.SEP_BOX) -> VBoxContainer:
	var stack := VBoxContainer.new()
	stack.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	stack.add_theme_constant_override("separation", separation)
	return stack


func _rows(group: TitledGroup) -> VBoxContainer:
	var box := _stack(ThemePalette.FORM_ROW_GAP)
	group.content.add_child(box)
	return box


func _note_label(text: String, variation: String = "Caption") -> Label:
	var label := Label.new()
	label.text = text
	label.theme_type_variation = variation
	label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	label.set_meta("config_note", true)
	return label


func _prepare_field_control(control: Control) -> void:
	if control is LineEdit or control is OptionButton or control is SpinBox:
		control.custom_minimum_size.y = maxf(
				control.custom_minimum_size.y, ThemePalette.CONTROL_H)


func _form_grid(grid_name: String) -> FormGrid:
	var grid := FormGrid.new()
	grid.set_meta("config_grid", true)
	grid.set_meta("config_grid_name", grid_name)
	return grid


func _add_form_field(grid: FormGrid, label_text: String, control: Control,
		tip: String, span: int) -> SettingRow:
	_prepare_field_control(control)
	control.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	var field := SettingRow.new(label_text, control, tip, SettingRow.Layout.INLINE)
	field.set_meta("column_span", clampi(span, 1, FormGrid.COLUMNS))
	field.set_meta("config_form_field", label_text)
	if not label_text.is_empty():
		field.set_meta("config_field_label", label_text)
	grid.add_child(field)
	return field


func _add_metric_field(grid: FormGrid, label_text: String, control: Control,
		tip: String, span: int) -> SettingRow:
	var field := _add_form_field(grid, label_text, control, tip, span)
	field.set_meta("config_metric", label_text)
	field.size_flags_vertical = Control.SIZE_SHRINK_BEGIN
	control.set_meta("config_metric", label_text)
	return field


## 文件名过滤区沿用原布局：左侧标签列 + 右侧填充输入框。
func _field(label_text: String, control: Control, tip: String) -> SettingRow:
	_prepare_field_control(control)
	control.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	return SettingRow.new(label_text, control, tip, SettingRow.Layout.FILTER)


func _check(text: String, tip: String) -> CheckBox:
	var check := CheckBox.new()
	check.text = text
	check.tooltip_text = tip
	# 只让勾选图标与文字本身响应点击，行内空白区域不再触发切换。
	check.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	check.custom_minimum_size.y = ThemePalette.CONTROL_H
	check.set_meta("config_toggle", text)
	return check


func _spin(minimum: float, maximum: float, step: float) -> SpinBox:
	var spin := SpinBox.new()
	spin.min_value = minimum
	spin.max_value = maximum
	spin.step = step
	spin.custom_minimum_size = Vector2(
			ThemePalette.FORM_SPIN_MIN_W, ThemePalette.CONTROL_H)
	spin.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	spin.allow_greater = false
	spin.allow_lesser = false
	return spin


func _fill_combo(combo: OptionButton, items: Array) -> void:
	combo.clear()
	for item in items:
		combo.add_item(str(item))


func _fill_value_combo(combo: OptionButton, items: Array) -> void:
	combo.clear()
	for item in items:
		if typeof(item) != TYPE_DICTIONARY:
			continue
		var entry: Dictionary = item
		combo.add_item(str(entry.get("label", "")))
		combo.set_item_metadata(combo.item_count - 1, str(entry.get("value", "")))


func _fill_reasoning_combo(combo: OptionButton) -> void:
	combo.clear()
	for item in REASONING_ITEMS:
		if typeof(item) != TYPE_DICTIONARY:
			continue
		var entry: Dictionary = item
		combo.add_item(str(entry.get("label", "")))
		combo.set_item_metadata(combo.item_count - 1, str(entry.get("value", "")))


func _select_combo_text(combo: OptionButton, value: String) -> void:
	for index in range(combo.item_count):
		if combo.get_item_text(index) == value:
			combo.select(index)
			return


func _combo_has_text(combo: OptionButton, value: String) -> bool:
	for index in range(combo.item_count):
		if combo.get_item_text(index) == value:
			return true
	return false


func _combo_metadata(combo: OptionButton) -> String:
	if combo.selected < 0:
		return ""
	return str(combo.get_item_metadata(combo.selected))


func _select_combo_metadata(combo: OptionButton, value: String) -> bool:
	for index in range(combo.item_count):
		if str(combo.get_item_metadata(index)) == value:
			combo.select(index)
			return true
	return false


func _current_provider_id() -> String:
	var provider_id := _combo_metadata(_provider_combo)
	return provider_id if not provider_id.is_empty() else DEFAULT_PROVIDER_ID


func _current_protocol_id() -> String:
	var protocol_id := _combo_metadata(_protocol_combo)
	return protocol_id if not protocol_id.is_empty() else DEFAULT_PROTOCOL_ID


func _provider_spec(provider_id: String) -> Dictionary:
	for item in _providers:
		if typeof(item) != TYPE_DICTIONARY:
			continue
		var provider: Dictionary = item
		if str(provider.get("id", "")) == provider_id:
			return provider
	return {}


func _provider_label(provider_id: String, spec: Dictionary) -> String:
	var label := ""
	if not spec.is_empty():
		label = str(spec.get("label", ""))
	if label.is_empty():
		label = "DeepSeek" if provider_id == DEFAULT_PROVIDER_ID else provider_id
	if label.is_empty():
		label = DEFAULT_PROVIDER_ID
	return label


func _provider_models(spec: Dictionary) -> Array:
	var models: Array = []
	if spec.is_empty():
		return models
	var raw: Variant = spec.get("models", [])
	if typeof(raw) == TYPE_ARRAY:
		for item in raw:
			var model_id := str(item).strip_edges()
			if not model_id.is_empty() and not models.has(model_id):
				models.append(model_id)
	return models


func _provider_env_names(provider_id: String, spec: Dictionary) -> Array:
	var names: Array = []
	if not spec.is_empty():
		var raw: Variant = spec.get("env_vars", [])
		if typeof(raw) == TYPE_ARRAY:
			for item in raw:
				var env_name := str(item).strip_edges()
				if not env_name.is_empty() and not names.has(env_name):
					names.append(env_name)
	elif provider_id == _saved_provider_id and not _env_var.is_empty():
		names.append(_env_var)
	return names


func _join_names(names: Array) -> String:
	var parts := PackedStringArray()
	for name in names:
		parts.append(str(name))
	return " / ".join(parts)


func _provider_key_state(provider_id: String) -> Dictionary:
	if _has_key_state_map:
		if _stored_key_states.has(provider_id) \
				and typeof(_stored_key_states[provider_id]) == TYPE_DICTIONARY:
			var state: Dictionary = _stored_key_states[provider_id]
			return state
		return {}
	if provider_id == _saved_provider_id and _has_stored_key:
		return {"ok": _key_ok, "error": _key_msg}
	return {}


func _provider_uses_env_key(provider_id: String) -> bool:
	if _has_env_provider_map:
		return _env_key_providers.has(provider_id)
	return provider_id == _saved_provider_id and _env_key


func _selected_provider_has_stored_key() -> bool:
	return not _provider_key_state(_current_provider_id()).is_empty()


func _apply_catalogs(msg: Dictionary) -> void:
	if msg.has("providers") and typeof(msg.get("providers")) == TYPE_ARRAY:
		var providers: Array = []
		for item in msg.get("providers"):
			if typeof(item) != TYPE_DICTIONARY:
				continue
			var provider: Dictionary = item
			if str(provider.get("id", "")).strip_edges().is_empty():
				continue
			providers.append(provider)
		_providers = providers
		_rebuild_provider_combo()
		_rebuild_catalog_combo(_merge_provider_combo, _providers)
	if msg.has("protocols") and typeof(msg.get("protocols")) == TYPE_ARRAY:
		var protocols: Array = []
		for item in msg.get("protocols"):
			if typeof(item) != TYPE_DICTIONARY:
				continue
			var protocol: Dictionary = item
			if str(protocol.get("id", "")).strip_edges().is_empty():
				continue
			protocols.append(protocol)
		_protocols = protocols
		_rebuild_protocol_combo()
		_rebuild_catalog_combo(_merge_protocol_combo, _protocols)
	if msg.has("filename_hint_defaults") \
			and typeof(msg.get("filename_hint_defaults")) == TYPE_DICTIONARY:
		_default_hint_tokens = msg.get("filename_hint_defaults")


func _rebuild_provider_combo() -> void:
	var previous := _combo_metadata(_provider_combo)
	_provider_combo.clear()
	var target := -1
	for item in _providers:
		var provider: Dictionary = item
		var provider_id := str(provider.get("id", ""))
		var label := str(provider.get("label", ""))
		if label.is_empty():
			label = provider_id
		_provider_combo.add_item(label)
		var index := _provider_combo.item_count - 1
		_provider_combo.set_item_metadata(index, provider_id)
		if provider_id == previous:
			target = index
	if target < 0 and _provider_combo.item_count > 0:
		target = 0
	if target >= 0:
		_provider_combo.select(target)


func _rebuild_protocol_combo() -> void:
	var previous := _combo_metadata(_protocol_combo)
	_protocol_combo.clear()
	var target := -1
	for item in _protocols:
		var protocol: Dictionary = item
		var protocol_id := str(protocol.get("id", ""))
		var label := str(protocol.get("label", ""))
		if label.is_empty():
			label = protocol_id
		_protocol_combo.add_item(label)
		var index := _protocol_combo.item_count - 1
		_protocol_combo.set_item_metadata(index, protocol_id)
		if protocol_id == previous:
			target = index
	if target < 0 and _protocol_combo.item_count > 0:
		target = 0
	if target >= 0:
		_protocol_combo.select(target)


func _rebuild_catalog_combo(combo: OptionButton, items: Array) -> void:
	var previous := _combo_metadata(combo)
	combo.clear()
	var target := -1
	for item in items:
		if typeof(item) != TYPE_DICTIONARY:
			continue
		var entry: Dictionary = item
		var item_id := str(entry.get("id", ""))
		if item_id.is_empty():
			continue
		var label := str(entry.get("label", ""))
		if label.is_empty():
			label = item_id
		combo.add_item(label)
		var index := combo.item_count - 1
		combo.set_item_metadata(index, item_id)
		if item_id == previous:
			target = index
	if target < 0 and combo.item_count > 0:
		target = 0
	if target >= 0:
		combo.select(target)


func _on_provider_selected(index: int) -> void:
	if _loading or index < 0 or index >= _provider_combo.item_count:
		return
	var provider_id := str(_provider_combo.get_item_metadata(index))
	if provider_id == "custom":
		# 自定义端点保留当前协议、地址与模型，只按目录刷新模型下拉。
		_setup_model_combo(_current_model(), _is_custom_model_selected())
	else:
		var spec := _provider_spec(provider_id)
		_select_combo_metadata(_protocol_combo, str(spec.get("protocol", DEFAULT_PROTOCOL_ID)))
		# 标准供应商的接口地址取自目录，不要求界面手动填写。
		_api_base_url = str(spec.get("base_url", DEEPSEEK_BASE_URL)) \
				if not spec.is_empty() else DEEPSEEK_BASE_URL
		var default_model := str(spec.get("default_model", ""))
		if default_model.is_empty():
			default_model = _current_model()
		_setup_model_combo(default_model)
	if _pending_kind.is_empty():
		_set_result("", "idle")
	_update_key_hint()
	_update_buttons()


func _on_protocol_selected(index: int) -> void:
	if _loading or index < 0 or index >= _protocol_combo.item_count:
		return
	var spec := _provider_spec(_current_provider_id())
	if not spec.is_empty():
		_api_base_url = str(spec.get("base_url", DEEPSEEK_BASE_URL))
	_update_key_hint()
	_update_buttons()


func _on_merge_source_changed(index: int) -> void:
	if _loading or index < 0 or index >= _merge_source_combo.item_count:
		return
	_update_merge_controls()


func _on_merge_provider_selected(index: int) -> void:
	if _loading or index < 0 or index >= _merge_provider_combo.item_count:
		return
	var provider_id := str(_merge_provider_combo.get_item_metadata(index))
	var spec := _provider_spec(provider_id)
	if not spec.is_empty():
		_select_combo_metadata(_merge_protocol_combo,
				str(spec.get("protocol", DEFAULT_PROTOCOL_ID)))
		_merge_base_url_edit.text = str(spec.get("base_url", ""))
	_update_merge_controls()


func _on_merge_reasoning_changed(index: int) -> void:
	if _loading or index < 0:
		return
	_update_merge_controls()


func _update_merge_controls() -> void:
	if _merge_source_combo == null or _merge_provider_combo == null:
		return
	var writable := _connected and _pending_kind.is_empty() and not _loading
	var secondary := _combo_metadata(_merge_source_combo) == "secondary"
	_merge_enabled_check.disabled = not writable
	_merge_source_combo.disabled = not writable
	_merge_batch_spin.editable = writable
	_merge_concurrency_spin.editable = writable
	_merge_provider_combo.disabled = not writable or not secondary
	_merge_protocol_combo.disabled = not writable or not secondary
	_merge_base_url_edit.editable = writable and secondary
	_merge_model_edit.editable = writable and secondary
	_merge_key_edit.editable = writable and secondary
	_merge_key_save_button.disabled = not writable or not secondary
	_merge_reasoning_combo.disabled = not writable
	_merge_budget_spin.editable = writable
	if secondary:
		_merge_hint.text = (
			"使用第二模型：请显式填写 DeepSeek 模型名（deepseek-flash / deepseek-v4-pro）。"
			+ "同一供应商沿用主 API Key，也可用 NOVEL_TRANSLATOR_MERGE_API_KEY 提供独立 Key。"
			+ "合并思考单独设置，默认 high；可显式选 off/low/high/max。")
	else:
		_merge_hint.text = "与主翻译 API 相同：复用 DeepSeek 模型；合并思考单独设置，默认 high；输出上限沿用主翻译设置。"


func _is_custom_model_selected() -> bool:
	return _model_combo.selected >= 0 \
			and _model_combo.get_item_text(_model_combo.selected) == MODEL_CUSTOM


func _model_choices(current: String) -> Array:
	var items: Array = []
	var provider_id := _current_provider_id()
	var models: Array = []
	if _fetched_models.has(provider_id) and typeof(_fetched_models[provider_id]) == TYPE_ARRAY:
		for model in _fetched_models[provider_id]:
			var fetched := str(model).strip_edges()
			if MODEL_ITEMS.has(fetched) and not models.has(fetched):
				models.append(fetched)
	else:
		models = _provider_models(_provider_spec(provider_id))
	if models.is_empty():
		for item in MODEL_ITEMS:
			var fallback := str(item)
			if not fallback.is_empty() and not models.has(fallback):
				models.append(fallback)
	for model in models:
		if not items.has(model):
			items.append(model)
	if not current.is_empty() and current != MODEL_CUSTOM and not items.has(current):
		items.append(current)
	return items


func _default_model_text() -> String:
	var spec := _provider_spec(_current_provider_id())
	if not spec.is_empty():
		var default_model := str(spec.get("default_model", ""))
		if not default_model.is_empty():
			return default_model
	if not MODEL_ITEMS.is_empty():
		return str(MODEL_ITEMS[0])
	return ""


func _setup_model_combo(current: String, keep_custom: bool = false) -> void:
	var items := _model_choices(current)
	_fill_combo(_model_combo, items)
	if keep_custom and current != MODEL_CUSTOM:
		_select_combo_text(_model_combo, MODEL_CUSTOM)
		_model_custom.text = current
		_model_custom.visible = true
		return
	var target := current
	if target.is_empty() or target == MODEL_CUSTOM or not _combo_has_text(_model_combo, target):
		target = _default_model_text()
	if target.is_empty() or target == MODEL_CUSTOM or not _combo_has_text(_model_combo, target):
		target = ""
		if _model_combo.item_count > 0:
			target = _model_combo.get_item_text(0)
	_select_combo_text(_model_combo, target)
	_model_custom.text = ""
	_model_custom.visible = _is_custom_model_selected()


func _on_model_selected(index: int) -> void:
	var custom := _model_combo.get_item_text(index) == MODEL_CUSTOM
	_model_custom.visible = custom
	if custom:
		_model_custom.grab_focus()
	_update_total_concurrency_limit()


func _current_model() -> String:
	if _model_combo.selected < 0:
		return ""
	var text := _model_combo.get_item_text(_model_combo.selected)
	if text == MODEL_CUSTOM:
		return _model_custom.text.strip_edges()
	return text


func _model_total_concurrency_limit(model: String) -> int:
	if MODEL_MAX_TOTAL_CONCURRENCY.has(model):
		return int(MODEL_MAX_TOTAL_CONCURRENCY[model])
	# Unknown/custom names are normalized to the default flash model on save.
	return int(MODEL_MAX_TOTAL_CONCURRENCY["deepseek-flash"])


func _update_total_concurrency_limit(clamp_value: bool = true) -> void:
	if _max_concurrency_spin == null:
		return
	var model := _current_model()
	var limit := _model_total_concurrency_limit(model)
	_max_concurrency_spin.max_value = float(limit)
	if clamp_value and _max_concurrency_spin.value > float(limit):
		_max_concurrency_spin.value = float(limit)
	_max_concurrency_spin.tooltip_text = (
		"所有书本、所有 API 阶段合计同时在途的请求上限（默认 256）。"
		+ "当前模型 %s 的上限为 %d；必须严格大于翻译并发数和合并并发数。"
		% [model if not model.is_empty() else "未知", limit])


# ================================================================ 读写

func _request_config() -> void:
	if not _pending_kind.is_empty():
		_refresh_dirty_indicator()
		return
	if not NetClient.is_authenticated():
		_connected = false
		_update_buttons()
		_refresh_dirty_indicator()
		return
	_connected = true
	_pending_kind = "get"
	_pending_id = 0
	_pending_provider = ""
	_pending_id = int(NetClient.send_command(JntProto.CMD_CONFIG_GET, {}))
	_update_buttons()
	_refresh_dirty_indicator()


func _on_connected() -> void:
	_connected = true
	_pending_kind = ""
	_pending_id = 0
	_pending_provider = ""
	_submitted_state = {}
	_request_config()
	_request_ocr_environment()
	_update_key_hint()
	_update_buttons()
	_refresh_dirty_indicator()


func _on_disconnected() -> void:
	_connected = false
	var was_api_pending := _pending_kind == "api_test" or _pending_kind == "api_list"
	_pending_kind = ""
	_pending_id = 0
	_pending_provider = ""
	_save_includes_key = false
	_submitted_state = {}
	_set_status("与后端断开连接，等待自动重连…", "warn")
	if was_api_pending:
		_set_result("与后端断开连接，操作已中断", "error")
	_env_loading = false
	_model_loading = false
	_env_request_id = 0
	_model_request_id = 0
	if _ocr_env_status != null:
		_ocr_env_status.set_status("与后端断开连接，OCR 环境状态未知", "warn")
		_ocr_env_detail.set_status("", "idle")
	_update_key_hint()
	_update_buttons()
	_refresh_dirty_indicator()


func _on_visibility_changed() -> void:
	if visible:
		_request_config()
		if NetClient.is_authenticated():
			_request_ocr_environment()


func _is_dirty() -> bool:
	if _loaded_state.is_empty():
		return false
	return _form_state() != _loaded_state or not _key_edit.text.is_empty()


func _wire_dirty_tracking() -> void:
	_connect_dirty_controls(self)


func _connect_dirty_controls(node: Node) -> void:
	for child in node.get_children():
		if child is SpinBox:
			var spin := child as SpinBox
			if not spin.value_changed.is_connected(_on_dirty_spin_changed):
				spin.value_changed.connect(_on_dirty_spin_changed)
			continue
		if child is OptionButton:
			var option := child as OptionButton
			if not option.item_selected.is_connected(_on_dirty_option_selected):
				option.item_selected.connect(_on_dirty_option_selected)
			continue
		if child is CheckBox:
			var check := child as CheckBox
			if not check.toggled.is_connected(_on_dirty_check_toggled):
				check.toggled.connect(_on_dirty_check_toggled)
			continue
		if child is LineEdit:
			var edit := child as LineEdit
			if not edit.text_changed.is_connected(_on_dirty_text_changed):
				edit.text_changed.connect(_on_dirty_text_changed)
			continue
		_connect_dirty_controls(child)


func _on_dirty_spin_changed(_value: float) -> void:
	if _loading:
		return
	_refresh_dirty_indicator()


func _on_dirty_option_selected(_index: int) -> void:
	if _loading:
		return
	_refresh_dirty_indicator()


func _on_dirty_check_toggled(_pressed: bool) -> void:
	if _loading:
		return
	_refresh_dirty_indicator()


func _on_dirty_text_changed(_text: String) -> void:
	if _loading:
		return
	_refresh_dirty_indicator()


func _refresh_dirty_indicator() -> void:
	if _dirty_label == null:
		return
	if _loaded_state.is_empty():
		var pending_read := _pending_kind == "get"
		_dirty_label.set_status(
				"正在读取配置…" if pending_read else "配置尚未读取", "idle")
		_dirty_label.tooltip_text = (
				"正在从后端读取已保存配置。" if pending_read
				else "连接后端并读取配置后，这里会显示保存状态。")
		_dirty_label.set_meta("config_dirty", false)
		return
	var form_changed := _form_state() != _loaded_state
	var key_changed := not _key_edit.text.is_empty()
	if form_changed or key_changed:
		_dirty_label.set_status("有未保存的修改", "warn")
		var detail := "当前表单包含尚未保存的修改；点击“保存配置”后生效。"
		if key_changed:
			detail += " API Key 输入框中的新密钥也尚未保存。"
		_dirty_label.tooltip_text = detail
		_dirty_label.set_meta("config_dirty", true)
	else:
		_dirty_label.set_status("所有修改已保存", "idle")
		_dirty_label.tooltip_text = "当前表单与已保存配置一致。"
		_dirty_label.set_meta("config_dirty", false)


func _split_hint_tokens(text: String) -> Array:
	var tokens: Array = []
	var seen: Dictionary = {}
	var normalized := text.replace("，", ",").replace("\r", ",").replace("\n", ",")
	for raw in normalized.split(",", false):
		var token := str(raw).strip_edges()
		if token.is_empty():
			continue
		var dedupe_key := token.to_lower()
		if seen.has(dedupe_key):
			continue
		seen[dedupe_key] = true
		tokens.append(token)
	return tokens


func _hint_tokens_text(tokens: Variant) -> String:
	if typeof(tokens) != TYPE_ARRAY:
		return ""
	var parts := PackedStringArray()
	for item in tokens:
		var token := str(item).strip_edges()
		if not token.is_empty():
			parts.append(token)
	return ", ".join(parts)


func _hint_form_value(edit: LineEdit) -> String:
	return _hint_tokens_text(_split_hint_tokens(edit.text))


func _form_state() -> Dictionary:
	return {
		"api.provider": _current_provider_id(),
		"api.protocol": _current_protocol_id(),
		"api.base_url": _api_base_url,
		"api.model": _current_model(),
		"api.temperature": _temp_spin.value,
		"api.max_output_tokens": int(_max_tokens_spin.value),
		"api.max_concurrency": int(_max_concurrency_spin.value),
		"api.timeout_seconds": int(_timeout_spin.value),
		"api.retries": int(_retries_spin.value),
		"api.max_retry_wait_seconds": int(_max_retry_wait_spin.value),
		"api.reasoning_mode": _combo_metadata(_reasoning_combo),
		"api.reasoning_budget_tokens": int(_reasoning_budget_spin.value),
		"ocr.backend": "ndlocr48",
		"ocr.lanes": int(_ocr_lanes_spin.value),
		"filename_hints.cover": _hint_form_value(_hint_cover_edit),
		"filename_hints.illustration": _hint_form_value(_hint_illustration_edit),
		"filename_hints.toc": _hint_form_value(_hint_toc_edit),
		"filename_hints.copyright": _hint_form_value(_hint_copyright_edit),
		"filename_hints.blank": _hint_form_value(_hint_blank_edit),
		"translation.max_source_chars": int(_max_source_spin.value),
		"translation.max_blocks": int(_max_blocks_spin.value),
		"translation.concurrency": int(_translation_concurrency_spin.value),
		"translation.glossary_path": _glossary_edit.text.strip_edges(),
		"translation.series_glossary_path": _series_glossary_edit.text.strip_edges(),
		"translation.prompt_path": _prompt_edit.text.strip_edges(),
		"translation.style_notes_path": _style_notes_edit.text.strip_edges(),
		"translation.extract_glossary": _extract_glossary_check.button_pressed,
		"translation.context_paragraphs": int(_context_paragraphs_spin.value),
		"glossary_generation.enabled": _generate_glossary_check.button_pressed,
		"paragraph_merge.enabled": _merge_enabled_check.button_pressed,
		"paragraph_merge.api_source": _combo_metadata(_merge_source_combo),
		"paragraph_merge.provider": _combo_metadata(_merge_provider_combo),
		"paragraph_merge.protocol": _combo_metadata(_merge_protocol_combo),
		"paragraph_merge.base_url": _merge_base_url_edit.text.strip_edges(),
		"paragraph_merge.model": _merge_model_edit.text.strip_edges(),
		"paragraph_merge.reasoning_mode": _combo_metadata(_merge_reasoning_combo),
		"paragraph_merge.reasoning_budget_tokens": int(_merge_budget_spin.value),
		"paragraph_merge.batch_blocks": int(_merge_batch_spin.value),
		"paragraph_merge.concurrency": int(_merge_concurrency_spin.value),
		"runtime.log_keep": int(_log_keep_spin.value),
	}


func _apply_config(msg: Dictionary) -> void:
	_loading = true
	var cfg_value: Variant = msg.get("config", {})
	var cfg: Dictionary = cfg_value if typeof(cfg_value) == TYPE_DICTIONARY else {}
	var api_value: Variant = cfg.get("api", {})
	var api: Dictionary = api_value if typeof(api_value) == TYPE_DICTIONARY else {}
	var ocr_value: Variant = cfg.get("ocr", {})
	var ocr: Dictionary = ocr_value if typeof(ocr_value) == TYPE_DICTIONARY else {}
	var translation_value: Variant = cfg.get("translation", {})
	var translation: Dictionary = translation_value if typeof(translation_value) == TYPE_DICTIONARY else {}
	var runtime_value: Variant = cfg.get("runtime", {})
	var runtime_cfg: Dictionary = runtime_value if typeof(runtime_value) == TYPE_DICTIONARY else {}

	_apply_catalogs(msg)
	var provider_id := str(api.get("provider", DEFAULT_PROVIDER_ID))
	if provider_id.is_empty():
		provider_id = DEFAULT_PROVIDER_ID
	if not _select_combo_metadata(_provider_combo, provider_id):
		if _provider_combo.item_count > 0:
			_provider_combo.select(0)
	var spec := _provider_spec(_current_provider_id())
	var protocol_id := str(api.get("protocol", ""))
	if protocol_id.is_empty():
		protocol_id = str(spec.get("protocol", DEFAULT_PROTOCOL_ID)) if not spec.is_empty() else DEFAULT_PROTOCOL_ID
	if not _select_combo_metadata(_protocol_combo, protocol_id):
		if _protocol_combo.item_count > 0:
			_protocol_combo.select(0)

	var fallback_url := str(spec.get("base_url", DEEPSEEK_BASE_URL)) \
			if not spec.is_empty() else DEEPSEEK_BASE_URL
	var saved_base_url := str(api.get("base_url", fallback_url)).strip_edges()
	_api_base_url = saved_base_url if not saved_base_url.is_empty() else fallback_url
	_ocr_lanes_spin.value = float(ocr.get("lanes", 1))
	var model_value := str(api.get("model", ""))
	if model_value.is_empty() and not spec.is_empty():
		model_value = str(spec.get("default_model", ""))
	if model_value.is_empty():
		model_value = str(MODEL_ITEMS[0])
	_setup_model_combo(model_value)
	_max_concurrency_spin.value = float(
			api.get("max_concurrency", DEFAULT_MAX_TOTAL_CONCURRENCY))
	_update_total_concurrency_limit(false)
	_temp_spin.value = float(api.get("temperature", 0.35))
	_max_tokens_spin.value = float(api.get("max_output_tokens", 65536))
	_timeout_spin.value = float(api.get("timeout_seconds", 180))
	_retries_spin.value = float(api.get("retries", 3))
	_max_retry_wait_spin.value = float(api.get("max_retry_wait_seconds", 60))
	var reasoning_value := str(api.get("reasoning_mode", "max"))
	if not _select_combo_metadata(_reasoning_combo, reasoning_value):
		_select_combo_metadata(_reasoning_combo, "max")
	_reasoning_budget_spin.value = float(api.get("reasoning_budget_tokens", 0))

	var hints_value: Variant = cfg.get("filename_hints", {})
	var hints: Dictionary = hints_value if typeof(hints_value) == TYPE_DICTIONARY else {}
	_hint_cover_edit.text = _hint_tokens_text(hints.get("cover", []))
	_hint_illustration_edit.text = _hint_tokens_text(hints.get("illustration", []))
	_hint_toc_edit.text = _hint_tokens_text(hints.get("toc", []))
	_hint_copyright_edit.text = _hint_tokens_text(hints.get("copyright", []))
	_hint_blank_edit.text = _hint_tokens_text(hints.get("blank", []))

	_max_source_spin.value = float(translation.get("max_source_chars", 9000))
	_max_blocks_spin.value = float(translation.get("max_blocks", 200))
	_translation_concurrency_spin.value = float(translation.get("concurrency", 64))
	_glossary_edit.text = str(translation.get("glossary_path", ""))
	_series_glossary_edit.text = str(translation.get("series_glossary_path", ""))
	_prompt_edit.text = str(translation.get("prompt_path", ""))
	_style_notes_edit.text = str(translation.get("style_notes_path", ""))
	_extract_glossary_check.button_pressed = bool(translation.get("extract_glossary", false))
	_context_paragraphs_spin.value = float(translation.get("context_paragraphs", 100))
	var generation_value: Variant = cfg.get("glossary_generation", {})
	var generation: Dictionary = generation_value if typeof(generation_value) == TYPE_DICTIONARY else {}
	_generate_glossary_check.button_pressed = bool(generation.get("enabled", true))
	_log_keep_spin.value = float(runtime_cfg.get("log_keep", 20))

	var merge_value: Variant = cfg.get("paragraph_merge", {})
	var merge: Dictionary = merge_value if typeof(merge_value) == TYPE_DICTIONARY else {}
	_merge_enabled_check.button_pressed = bool(merge.get("enabled", false))
	var merge_source := str(merge.get("api_source", "translation"))
	if not _select_combo_metadata(_merge_source_combo, merge_source):
		_select_combo_metadata(_merge_source_combo, "translation")
	var merge_provider := str(merge.get("provider", DEFAULT_PROVIDER_ID))
	if not _select_combo_metadata(_merge_provider_combo, merge_provider):
		if _merge_provider_combo.item_count > 0:
			_merge_provider_combo.select(0)
	var merge_spec := _provider_spec(_combo_metadata(_merge_provider_combo))
	var merge_protocol := str(merge.get("protocol", ""))
	if merge_protocol.is_empty():
		merge_protocol = str(merge_spec.get("protocol", DEFAULT_PROTOCOL_ID)) \
				if not merge_spec.is_empty() else DEFAULT_PROTOCOL_ID
	if not _select_combo_metadata(_merge_protocol_combo, merge_protocol):
		if _merge_protocol_combo.item_count > 0:
			_merge_protocol_combo.select(0)
	_merge_base_url_edit.text = str(merge.get("base_url", ""))
	_merge_model_edit.text = str(merge.get("model", ""))
	var merge_reasoning := str(merge.get("reasoning_mode", "high"))
	if not _select_combo_metadata(_merge_reasoning_combo, merge_reasoning):
		_select_combo_metadata(_merge_reasoning_combo, "high")
	_merge_budget_spin.value = float(merge.get("reasoning_budget_tokens", 0))
	_merge_batch_spin.value = float(merge.get("batch_blocks", 60))
	_merge_concurrency_spin.value = float(merge.get("concurrency", 64))

	_apply_key_state(msg)
	_loaded_state = _form_state()
	_loading = false
	_update_buttons()
	_refresh_dirty_indicator()


func _apply_key_state(msg: Dictionary) -> void:
	var cfg_value: Variant = msg.get("config", {})
	if typeof(cfg_value) == TYPE_DICTIONARY:
		var cfg: Dictionary = cfg_value
		var api_value: Variant = cfg.get("api", {})
		if typeof(api_value) == TYPE_DICTIONARY:
			var api: Dictionary = api_value
			var saved_provider := str(api.get("provider", ""))
			if not saved_provider.is_empty():
				_saved_provider_id = saved_provider
	if msg.has("env_var"):
		_env_var = str(msg.get("env_var", ""))
	_has_key_state_map = msg.has("stored_key_states") \
			and typeof(msg.get("stored_key_states")) == TYPE_DICTIONARY
	if _has_key_state_map:
		_stored_key_states = _sanitize_key_states(msg.get("stored_key_states"))
	else:
		_stored_key_states = {}
	_has_env_provider_map = msg.has("env_key_providers") \
			and typeof(msg.get("env_key_providers")) == TYPE_ARRAY
	_env_key_providers = []
	if _has_env_provider_map:
		for item in msg.get("env_key_providers"):
			var provider_id := str(item).strip_edges()
			if not provider_id.is_empty() and not _env_key_providers.has(provider_id):
				_env_key_providers.append(provider_id)
	_has_stored_key = bool(msg.get("has_key", false))
	_key_ok = bool(msg.get("key_ok", true))
	_key_msg = str(msg.get("key_msg", ""))
	_env_key = bool(msg.get("env_key", false))
	_update_key_hint()


func _sanitize_key_states(raw: Variant) -> Dictionary:
	var states: Dictionary = {}
	if typeof(raw) != TYPE_DICTIONARY:
		return states
	for key in raw.keys():
		var value: Variant = raw[key]
		if typeof(value) != TYPE_DICTIONARY:
			continue
		var entry: Dictionary = value
		states[str(key)] = {
			"ok": bool(entry.get("ok", false)),
			"error": str(entry.get("error", "")),
		}
	return states


func _update_key_hint() -> void:
	var provider_id := _current_provider_id()
	var spec := _provider_spec(provider_id)
	var label := _provider_label(provider_id, spec)
	var state := _provider_key_state(provider_id)
	var has_stored := not state.is_empty()
	var stored_ok := has_stored and bool(state.get("ok", false))
	var env_provider := _provider_uses_env_key(provider_id)
	var env_names := _provider_env_names(provider_id, spec)
	var requires_key := true
	if not spec.is_empty():
		requires_key = bool(spec.get("requires_api_key", true))

	_key_clear_button.visible = has_stored
	if has_stored and stored_ok:
		_key_edit.placeholder_text = "已保存；输入新 Key 可覆盖"
	elif has_stored:
		_key_edit.placeholder_text = "已保存但无法解密；请输入新 Key 覆盖"
	elif not requires_key and not env_provider:
		_key_edit.placeholder_text = "输入 %s API Key（可留空）" % label
	else:
		_key_edit.placeholder_text = "输入 %s API Key" % label

	if not _connected:
		_key_hint.set_status("等待连接后端…", "idle")
	elif has_stored and not stored_ok:
		var reason := str(state.get("error", ""))
		if reason.is_empty() and provider_id == _saved_provider_id:
			reason = _key_msg
		if reason.is_empty():
			reason = "未知错误"
		_key_hint.set_status("已保存的 API Key 无法解密（%s）——请重新输入并保存" % reason, "error")
	elif has_stored:
		_key_hint.set_status("已保存（留空不会改动）。使用 Windows DPAPI 加密，仅当前用户可解密。", "idle")
	elif env_provider:
		var names_text := _join_names(env_names)
		if names_text.is_empty():
			names_text = "环境变量"
		_key_hint.set_status("界面中尚未保存 Key；当前可以使用环境变量 %s。" % names_text, "idle")
	elif not requires_key:
		_key_hint.set_status("此供应商不需要 API Key；本地服务可留空。", "idle")
	else:
		_key_hint.set_status("尚未保存 API Key——填写后点「保存密钥」，或随「保存配置」一并保存。", "warn")


func _update_buttons() -> void:
	var busy := not _pending_kind.is_empty()
	var writable := _connected and not busy and not _loading
	_save_button.disabled = not writable
	_restore_button.disabled = not writable
	_key_save_button.disabled = not writable
	_key_clear_button.disabled = not writable or not _selected_provider_has_stored_key()
	_test_button.disabled = not writable
	_models_button.disabled = not writable
	_hint_reset_button.disabled = not writable
	_update_ocr_env_buttons()
	_update_merge_controls()


# ================================================================ OCR 环境

func _request_ocr_environment() -> void:
	if _ocr_env_status == null:
		return
	if not _connected or not NetClient.is_authenticated():
		_env_loading = false
		_ocr_env_status.set_status("后端尚未连接，无法检测 OCR 环境", "warn")
		_ocr_env_detail.set_status("", "idle")
		_update_ocr_env_buttons()
		return
	if _env_loading or _model_loading:
		return
	_env_loading = true
	_env_request_id = 0
	_ocr_env_status.set_status("正在检测 OCR 环境…", "idle")
	_ocr_env_detail.set_status("读取本机运行环境、模型文件与校验结果。", "idle")
	_update_ocr_env_buttons()
	_env_request_id = int(NetClient.send_command(JntProto.CMD_ENV_PROBE, {}))


func _on_refresh_ocr_environment() -> void:
	if _env_loading or _model_loading:
		return
	_request_ocr_environment()


func _on_prepare_ocr_environment() -> void:
	if _env_loading or _model_loading:
		return
	if not _connected or not NetClient.is_authenticated():
		_ocr_env_status.set_status("后端尚未连接，无法准备 OCR 环境", "error")
		_update_ocr_env_buttons()
		return
	_model_loading = true
	_model_request_id = 0
	_ocr_env_status.set_status("正在准备 OCR 环境与模型，请稍候…", "idle")
	_ocr_env_detail.set_status("需要下载或修复时可能耗时较长；完成后会自动刷新状态。", "idle")
	_update_ocr_env_buttons()
	_model_request_id = int(NetClient.send_command(JntProto.CMD_MODEL_PREPARE, {}))


func _on_ocr_environment_info(msg: Dictionary) -> void:
	if not _env_loading or int(msg.get("id", 0)) != _env_request_id:
		return
	_env_loading = false
	_apply_ocr_environment_summary(msg)
	_update_ocr_env_buttons()


func _apply_ocr_environment_summary(info: Dictionary) -> void:
	var summary := OcrEnvironmentFormat.summary(info)
	_ocr_env_status.set_status(str(summary.get("title", "OCR 环境状态未知")), str(summary.get("tone", "idle")))
	_ocr_env_detail.set_status(str(summary.get("detail", "")), "idle")


func _on_ocr_environment_ack(msg: Dictionary, _cmd: String) -> void:
	if not _model_loading or int(msg.get("id", 0)) != _model_request_id:
		return
	_model_loading = false
	if not bool(msg.get("ok", false)):
		_finish_ocr_environment_error(
				"OCR 环境准备失败", str(msg.get("error", "未知错误")))
		return
	_ocr_env_status.set_status("环境准备完成，正在刷新状态…", "idle")
	_update_ocr_env_buttons()
	_request_ocr_environment()


func _finish_ocr_environment_error(title: String, message: String) -> void:
	_env_loading = false
	_model_loading = false
	_ocr_env_status.set_status("%s：%s" % [title, message], "error")
	_ocr_env_detail.set_status("", "idle")
	_update_ocr_env_buttons()


func _update_ocr_env_buttons() -> void:
	if _refresh_ocr_button == null or _prepare_ocr_button == null:
		return
	var busy := not _connected or _env_loading or _model_loading
	_refresh_ocr_button.disabled = busy
	_prepare_ocr_button.disabled = busy


# ================================================================ 后端事件

func _on_backend_message(payload: Variant) -> void:
	if typeof(payload) != TYPE_DICTIONARY:
		return
	var msg: Dictionary = payload
	match str(msg.get("type", "")):
		JntProto.MSG_CONFIG_DATA:
			_on_config_data(msg)
		JntProto.MSG_CONFIG_ERROR:
			_on_config_error(msg)
		JntProto.MSG_ENV_INFO:
			_on_ocr_environment_info(msg)
		JntProto.MSG_ACK:
			_on_ack(msg)
		JntProto.MSG_ERROR:
			_on_backend_error(msg)


func _on_backend_error(msg: Dictionary) -> void:
	var message := str(msg.get("message", ""))
	var error_id := int(msg.get("id", 0))
	var cmd := str(msg.get("cmd", ""))
	if _env_loading and (error_id == _env_request_id or cmd == JntProto.CMD_ENV_PROBE):
		_finish_ocr_environment_error("环境探测失败", message)
		return
	if _model_loading and (error_id == _model_request_id or cmd == JntProto.CMD_MODEL_PREPARE):
		_finish_ocr_environment_error("OCR 环境准备失败", message)
		return
	if _loading:
		return
	if _pending_kind == "api_test" or _pending_kind == "api_list":
		_finish_api_pending(_api_error_text(message), "error")
		return
	_pending_kind = ""
	_pending_id = 0
	_pending_provider = ""
	_save_includes_key = false
	_submitted_state = {}
	_set_status("后端出错：%s" % _redacted_message(message), "error")
	_update_buttons()
	_refresh_dirty_indicator()


func _on_ack(msg: Dictionary) -> void:
	var ack_id := int(msg.get("id", 0))
	var cmd := str(msg.get("cmd", ""))
	if cmd == JntProto.CMD_MODEL_PREPARE or cmd == JntProto.CMD_MODEL_STATUS:
		_on_ocr_environment_ack(msg, cmd)
		return
	if _pending_kind.is_empty() or ack_id != _pending_id:
		return
	var kind := _pending_kind
	var ok := bool(msg.get("ok", false))
	if kind == "api_test" or kind == "api_list":
		if not ok:
			_finish_api_pending(_api_error_text(str(msg.get("error", ""))), "error")
			return
		if kind == "api_test":
			_on_api_test_ack(msg)
		else:
			_on_api_list_ack(msg)
		return
	if ok:
		# 配置类命令的成功数据由 config_data 落地；这里忽略紧随其后的 ack。
		return
	var error := str(msg.get("error", ""))
	if error.is_empty():
		error = "未知错误"
	_pending_kind = ""
	_pending_id = 0
	_pending_provider = ""
	_save_includes_key = false
	_submitted_state = {}
	_set_status("后端出错：%s" % _redacted_message(error), "error")
	_update_buttons()
	_refresh_dirty_indicator()


func _on_api_test_ack(msg: Dictionary) -> void:
	var result: Dictionary = {}
	var raw: Variant = msg.get("result", {})
	if typeof(raw) == TYPE_DICTIONARY:
		result = raw
	var provider_id := str(result.get("provider", _pending_provider))
	if provider_id.is_empty():
		provider_id = _current_provider_id()
	var model_name := str(result.get("model", ""))
	if model_name.is_empty():
		model_name = _current_model()
	var latency_ms := 0
	var latency_value: Variant = result.get("latency_ms", 0)
	if latency_value != null:
		latency_ms = int(latency_value)
	_finish_api_pending("连接成功：%s / %s（%d ms）" % [provider_id, model_name, latency_ms], "ok")


func _on_api_list_ack(msg: Dictionary) -> void:
	var result: Dictionary = {}
	var raw: Variant = msg.get("result", {})
	if typeof(raw) == TYPE_DICTIONARY:
		result = raw
	var provider_id := str(result.get("provider", _pending_provider))
	if provider_id.is_empty():
		provider_id = _pending_provider
	if provider_id.is_empty():
		provider_id = _current_provider_id()
	var model_ids: Array = []
	var raw_models: Variant = result.get("models", [])
	if typeof(raw_models) == TYPE_ARRAY:
		for item in raw_models:
			var model_id := ""
			if typeof(item) == TYPE_DICTIONARY:
				var model_info: Dictionary = item
				model_id = str(model_info.get("id", "")).strip_edges()
			else:
				model_id = str(item).strip_edges()
			if not model_id.is_empty() and not model_ids.has(model_id):
				model_ids.append(model_id)
	if model_ids.is_empty():
		_finish_api_pending(
			"未获取到模型；可使用内置的 deepseek-flash / deepseek-v4-pro，或稍后重试。", "warn")
		return
	_fetched_models[provider_id] = model_ids
	if provider_id == _current_provider_id():
		var was_custom := _is_custom_model_selected()
		var current := _current_model()
		_setup_model_combo(current, was_custom and not model_ids.has(current))
		_update_total_concurrency_limit()
	_finish_api_pending("已获取 %d 个模型" % model_ids.size(), "ok")


func _finish_api_pending(text: String, tone: String) -> void:
	_pending_kind = ""
	_pending_id = 0
	_pending_provider = ""
	_set_result(text, tone)
	_update_buttons()


func _redacted_message(text: String) -> String:
	var cleaned := text
	var key := _key_edit.text.strip_edges()
	if not key.is_empty():
		cleaned = cleaned.replace(key, "***")
	return cleaned


func _api_error_text(raw: String) -> String:
	var text := _redacted_message(raw.strip_edges())
	if text.is_empty():
		text = "操作失败，请检查 API 配置后重试"
	return text


func _on_config_error(msg: Dictionary) -> void:
	_loading = false
	_pending_kind = ""
	_pending_id = 0
	_pending_provider = ""
	var text := "配置文件无法读取：%s" % str(msg.get("message", "未知错误"))
	var backup := str(msg.get("backup_path", ""))
	if not backup.is_empty():
		text += "\n原文件已备份到：%s" % backup
	text += "\n请修复原文件，或确认后点击“备份并恢复默认配置”。程序不会自动覆盖它。"
	_config_error_label.text = text
	_config_error_label.visible = true
	_recover_button.visible = true
	_set_status("配置读取失败，等待你修复或恢复默认。", "error")
	_update_buttons()
	_refresh_dirty_indicator()


func _on_recover_config() -> void:
	if not _connected or _pending_kind != "":
		return
	var dialog := ConfirmationDialog.new()
	dialog.title = "备份并恢复默认配置"
	dialog.dialog_text = (
		"将把当前无法读取的配置文件再备份一份，然后写入默认配置。\n"
		+ "损坏文件中的 API Key 无法恢复，需要重新填写；正常配置的“恢复默认”会保留 Key。\n\n"
		+ "确定要继续吗？"
	)
	dialog.ok_button_text = "备份并恢复"
	dialog.cancel_button_text = "取消"
	dialog.confirmed.connect(_recover_confirmed)
	dialog.confirmed.connect(dialog.queue_free)
	dialog.canceled.connect(dialog.queue_free)
	add_child(dialog)
	dialog.popup_centered()


func _recover_confirmed() -> void:
	if _pending_kind != "" or not _connected:
		return
	_pending_kind = "recover"
	_pending_id = int(NetClient.send_command(JntProto.CMD_CONFIG_RECOVER, {}))
	_set_status("正在备份并恢复默认配置…", "idle")
	_update_buttons()


func _on_config_data(msg: Dictionary) -> void:
	_connected = true
	_config_error_label.visible = false
	_recover_button.visible = false
	var kind := _pending_kind
	if kind == "api_test" or kind == "api_list":
		# 与 API 操作无关的配置广播：保留 pending，等待对应 id 的 ack。
		_apply_key_state(msg)
		_update_buttons()
		_refresh_dirty_indicator()
		return
	_pending_kind = ""
	_pending_id = 0
	_pending_provider = ""
	var save_includes_key := _save_includes_key
	_save_includes_key = false
	var submitted := _submitted_state
	_submitted_state = {}
	var dirty := _is_dirty()
	var incoming_provider := ""
	var cfg_value: Variant = msg.get("config", {})
	if typeof(cfg_value) == TYPE_DICTIONARY:
		var cfg: Dictionary = cfg_value
		var api_value: Variant = cfg.get("api", {})
		if typeof(api_value) == TYPE_DICTIONARY:
			var api: Dictionary = api_value
			incoming_provider = str(api.get("provider", ""))
	var provider_differs := not incoming_provider.is_empty() \
			and incoming_provider != _current_provider_id()

	if kind == "save":
		# 保存成功的回包：若提交后表单未被再次修改，就按后端结果同步并清除 dirty；
		# 若等待期间又改了表单，则只更新 Key 状态，不覆盖新改动。
		if submitted.is_empty() or _form_state() == submitted:
			_apply_config(msg)
		else:
			_apply_key_state(msg)
		if save_includes_key:
			_key_edit.text = ""
			_set_status("配置与 API Key 已保存", "ok")
		else:
			_set_status("配置已保存", "ok")
	elif kind == "restore":
		if submitted.is_empty() or _form_state() == submitted:
			_apply_config(msg)
		else:
			_apply_key_state(msg)
		_set_status("已恢复默认配置（API Key 保留）", "ok")
	elif kind == "key_save":
		if dirty or provider_differs:
			_apply_key_state(msg)
		else:
			_apply_config(msg)
		_key_edit.text = ""
		_set_status("API Key 已保存（本机加密）", "ok")
	elif kind == "merge_key_save":
		_apply_key_state(msg)
		_merge_key_edit.text = ""
		_set_status("第二模型 API Key 已保存（本机加密）", "ok")
	elif kind == "key_clear":
		if dirty or provider_differs:
			_apply_key_state(msg)
		else:
			_apply_config(msg)
		_key_edit.text = ""
		_set_status("已清除已保存的 API Key", "ok")
	elif kind == "get":
		if dirty:
			_apply_key_state(msg)
			_set_status("已从后端读取配置（本页有未保存改动，未覆盖）", "warn")
		else:
			_apply_config(msg)
			_set_status("", "idle")
	else:
		if dirty:
			_apply_key_state(msg)
			_set_status("配置已在其他窗口更新（本页有未保存改动，未覆盖）", "warn")
		else:
			_apply_config(msg)
			_set_status("配置已在其他窗口更新", "idle")
	_update_buttons()
	_refresh_dirty_indicator()


# ================================================================ 动作

func _on_save() -> void:
	if _loading or not _pending_kind.is_empty():
		return
	if not _connected:
		_set_status("后端尚未连接，无法保存配置", "error")
		return
	var model := _current_model()
	if model.is_empty():
		_set_status("模型名不能为空", "error")
		return
	var total_concurrency := int(_max_concurrency_spin.value)
	var model_limit := _model_total_concurrency_limit(model)
	if total_concurrency > model_limit:
		_set_status(
				"总最大并发数不能超过当前模型上限 %d" % model_limit, "error")
		return
	var single_book_concurrency := maxi(
			int(_translation_concurrency_spin.value),
			int(_merge_concurrency_spin.value))
	if total_concurrency <= single_book_concurrency:
		_set_status(
				"总最大并发数必须大于翻译/合并单书并发（至少 %d）"
				% (single_book_concurrency + 1), "error")
		return
	var key := _key_edit.text.strip_edges()
	_save_includes_key = not key.is_empty()
	_pending_kind = "save"
	_pending_id = 0
	_pending_provider = ""
	_submitted_state = _form_state()
	_set_status("正在保存配置…", "idle")
	var args := {"config": {
		"api": {
			"provider": _current_provider_id(),
			"protocol": _current_protocol_id(),
			"base_url": _api_base_url,
			"model": model,
			"temperature": float(_temp_spin.value),
			"max_output_tokens": int(_max_tokens_spin.value),
			"max_concurrency": int(_max_concurrency_spin.value),
			"timeout_seconds": int(_timeout_spin.value),
			"retries": int(_retries_spin.value),
			"max_retry_wait_seconds": int(_max_retry_wait_spin.value),
			"reasoning_mode": _combo_metadata(_reasoning_combo),
			"reasoning_budget_tokens": int(_reasoning_budget_spin.value),
		},
		"ocr": {
			"backend": "ndlocr48",
			"lanes": int(_ocr_lanes_spin.value),
		},
		"filename_hints": {
			"cover": _split_hint_tokens(_hint_cover_edit.text),
			"illustration": _split_hint_tokens(_hint_illustration_edit.text),
			"toc": _split_hint_tokens(_hint_toc_edit.text),
			"copyright": _split_hint_tokens(_hint_copyright_edit.text),
			"blank": _split_hint_tokens(_hint_blank_edit.text),
		},
		"translation": {
			"max_source_chars": int(_max_source_spin.value),
			"max_blocks": int(_max_blocks_spin.value),
			"concurrency": int(_translation_concurrency_spin.value),
			"glossary_path": _glossary_edit.text.strip_edges(),
			"series_glossary_path": _series_glossary_edit.text.strip_edges(),
			"prompt_path": _prompt_edit.text.strip_edges(),
			"style_notes_path": _style_notes_edit.text.strip_edges(),
			"extract_glossary": _extract_glossary_check.button_pressed,
			"context_paragraphs": int(_context_paragraphs_spin.value),
		},
		"glossary_generation": {
			"enabled": _generate_glossary_check.button_pressed,
		},
		"paragraph_merge": {
			"enabled": _merge_enabled_check.button_pressed,
			"api_source": _combo_metadata(_merge_source_combo),
			"provider": _combo_metadata(_merge_provider_combo),
			"protocol": _combo_metadata(_merge_protocol_combo),
			"base_url": _merge_base_url_edit.text.strip_edges(),
			"model": _merge_model_edit.text.strip_edges(),
			"reasoning_mode": _combo_metadata(_merge_reasoning_combo),
			"reasoning_budget_tokens": int(_merge_budget_spin.value),
			"batch_blocks": int(_merge_batch_spin.value),
			"concurrency": int(_merge_concurrency_spin.value),
		},
		"runtime": {"log_keep": int(_log_keep_spin.value)},
	}}
	if not key.is_empty():
		args["api_key"] = key
	_pending_id = int(NetClient.send_command(JntProto.CMD_CONFIG_SET, args))
	_update_buttons()
	_refresh_dirty_indicator()


func _on_save_key() -> void:
	if _loading or not _pending_kind.is_empty():
		return
	if not _connected:
		_set_status("后端尚未连接，无法保存 API Key", "error")
		return
	var key := _key_edit.text.strip_edges()
	if key.is_empty():
		_set_status("请输入 API Key；留空不会清除已保存的密钥", "warn")
		return
	var provider_id := _current_provider_id()
	_pending_kind = "key_save"
	_pending_id = 0
	_pending_provider = ""
	_set_status("正在保存 API Key…", "idle")
	_pending_id = int(NetClient.send_command(
			JntProto.CMD_CONFIG_SET_API_KEY, {"key": key, "provider": provider_id}))
	_update_buttons()


func _on_save_merge_key() -> void:
	if _loading or not _pending_kind.is_empty():
		return
	if not _connected:
		_set_status("后端尚未连接，无法保存第二模型 API Key", "error")
		return
	var key := _merge_key_edit.text.strip_edges()
	if key.is_empty():
		_set_status("请输入第二模型供应商的 API Key", "warn")
		return
	var provider_id := _combo_metadata(_merge_provider_combo)
	if provider_id.is_empty():
		_set_status("请先选择第二模型供应商", "error")
		return
	_pending_kind = "merge_key_save"
	_pending_id = 0
	_pending_provider = provider_id
	_set_status("正在保存第二模型 API Key…", "idle")
	_pending_id = int(NetClient.send_command(
			JntProto.CMD_CONFIG_SET_API_KEY, {"key": key, "provider": provider_id}))
	_update_buttons()


func _on_clear_key() -> void:
	if _loading or not _pending_kind.is_empty() or not _connected:
		return
	var provider_id := _current_provider_id()
	var spec := _provider_spec(provider_id)
	var label := _provider_label(provider_id, spec)
	var env_names := _provider_env_names(provider_id, spec)
	var env_note := "环境变量不受影响。"
	if not env_names.is_empty():
		env_note = "环境变量 %s 不受影响。" % _join_names(env_names)
	var dialog := ConfirmationDialog.new()
	dialog.title = "清除已保存的 API Key"
	var prompt := "将清除 config.json 中为「%s」用 Windows DPAPI 加密保存的 API Key。\n" % label
	dialog.dialog_text = prompt + env_note + "\n\n确定要清除吗？"
	dialog.ok_button_text = "清除"
	dialog.cancel_button_text = "取消"
	dialog.confirmed.connect(_clear_key_confirmed)
	dialog.confirmed.connect(dialog.queue_free)
	dialog.canceled.connect(dialog.queue_free)
	add_child(dialog)
	dialog.popup_centered()


func _clear_key_confirmed() -> void:
	if _loading or _pending_kind != "" or not _connected:
		return
	var provider_id := _current_provider_id()
	_pending_kind = "key_clear"
	_pending_id = 0
	_pending_provider = ""
	_set_status("正在清除 API Key…", "idle")
	_pending_id = int(NetClient.send_command(
			JntProto.CMD_CONFIG_CLEAR_API_KEY, {"provider": provider_id}))
	_update_buttons()


func _on_reset_hint_tokens() -> void:
	if _loading or not _pending_kind.is_empty():
		return
	if _default_hint_tokens.is_empty():
		_set_status("尚未从后端取得默认词库", "warn")
		return
	_hint_cover_edit.text = _hint_tokens_text(_default_hint_tokens.get("cover", []))
	_hint_illustration_edit.text = _hint_tokens_text(
			_default_hint_tokens.get("illustration", []))
	_hint_toc_edit.text = _hint_tokens_text(_default_hint_tokens.get("toc", []))
	_hint_copyright_edit.text = _hint_tokens_text(
			_default_hint_tokens.get("copyright", []))
	_hint_blank_edit.text = _hint_tokens_text(_default_hint_tokens.get("blank", []))
	_set_status("已填入默认词库，点击「保存配置」后生效", "idle")
	_refresh_dirty_indicator()


func _on_restore() -> void:
	if _loading or not _pending_kind.is_empty() or not _connected:
		return
	var dialog := ConfirmationDialog.new()
	dialog.title = "恢复默认设置"
	dialog.dialog_text = (
		"将把配置恢复为后端默认值。\n"
		+ "已保存的 API Key、窗口尺寸和界面缩放会保留。\n\n确定要继续吗？"
	)
	dialog.ok_button_text = "恢复默认"
	dialog.cancel_button_text = "取消"
	dialog.confirmed.connect(_restore_confirmed)
	dialog.confirmed.connect(dialog.queue_free)
	dialog.canceled.connect(dialog.queue_free)
	add_child(dialog)
	dialog.popup_centered()


func _restore_confirmed() -> void:
	if _pending_kind != "" or not _connected:
		return
	_pending_kind = "restore"
	_pending_id = 0
	_pending_provider = ""
	_submitted_state = _form_state()
	_set_status("正在恢复默认配置…", "idle")
	_pending_id = int(NetClient.send_command(JntProto.CMD_CONFIG_RESTORE, {}))
	_update_buttons()


# ================================================================ 连接测试 / 获取模型

func _api_request_args(model_name: String) -> Dictionary:
	var args := {"api": {
		"provider": _current_provider_id(),
		"protocol": _current_protocol_id(),
		"base_url": _api_base_url,
		"model": model_name,
		"timeout_seconds": int(_timeout_spin.value),
		"reasoning_mode": _combo_metadata(_reasoning_combo),
		"reasoning_budget_tokens": int(_reasoning_budget_spin.value),
	}}
	var key := _key_edit.text.strip_edges()
	if not key.is_empty():
		args["key"] = key
	return args


func _on_test_connection() -> void:
	if _loading or not _pending_kind.is_empty():
		return
	if not _connected:
		_set_result("后端尚未连接，无法测试连接", "error")
		return
	var model_name := _current_model()
	if model_name.is_empty():
		_set_result("模型名不能为空", "error")
		return
	_start_api_command("api_test", JntProto.CMD_API_TEST_CONNECTION,
			_api_request_args(model_name), "正在测试连接…")


func _on_list_models() -> void:
	if _loading or not _pending_kind.is_empty():
		return
	if not _connected:
		_set_result("后端尚未连接，无法获取模型", "error")
		return
	_start_api_command("api_list", JntProto.CMD_API_LIST_MODELS,
			_api_request_args(_current_model()), "正在获取模型…")


func _start_api_command(kind: String, cmd: String, args: Dictionary, loading_text: String) -> void:
	_pending_kind = kind
	_pending_id = 0
	_pending_provider = _current_provider_id()
	_set_result(loading_text, "idle")
	_update_buttons()
	_pending_id = int(NetClient.send_command(cmd, args))


func _set_result(text: String, tone: String) -> void:
	if _result_label == null:
		return
	_result_label.set_status(text, tone)


func _set_status(text: String, tone: String) -> void:
	if _status == null:
		return
	_status.set_status(text, tone)
	_status.tooltip_text = text
