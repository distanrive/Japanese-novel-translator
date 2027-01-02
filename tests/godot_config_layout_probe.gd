extends SceneTree
## Headless geometry / interaction regression probe for the config page.
##
## Run from the repository root:
##   Godot_console.exe --headless --path godot_gui --script tests/godot_config_layout_probe.gd -- \
##       --no-backend-autostart --reset-window --ui-scale=1.25

const WIDE := Vector2i(1600, 1200)       # 1280×960 logical at 125%
const MINIMUM := Vector2i(1280, 800)     # 1024×640 logical at 125%
const EPS := 0.51
const PAGE_MARGIN := 16.0
const PAGE_GUTTER := 12.0
const CONTROL_H := 32.0
const FOOTER_BUTTON_H := 36.0
const MAX_FOOTER_H := 116.0
const EXPECTED_CARDS := ["api", "filename_hints", "ocr", "translation", "paragraph_merge"]
const EXPECTED_FORM_GRIDS := [
	"api_access",
	"api_key",
	"api_model",
	"api_params",
	"ocr_engine",
	"translation_numeric",
	"translation_paths_a",
	"translation_paths_b",
	"runtime_log",
	"paragraph_merge_options",
	"paragraph_merge_numeric",
]

var failures: Array[String] = []
var checks := 0


func _init() -> void:
	call_deferred("_run")


func _run() -> void:
	root.size = WIDE
	# Keep the probe away from any real local backend/config even if one happens
	# to be running while the offline test suite executes.
	var net := root.get_node_or_null("NetClient")
	if net != null:
		net.set("url", "ws://127.0.0.1:1")
		net.set("auto_reconnect", false)

	var app = load("res://scenes/app.tscn").instantiate()
	root.add_child(app)
	app.call("_show_page", "config")
	await _settle(14)
	var pages: Dictionary = app.get("_pages")
	var page: Control = pages.get("config")
	if page == null:
		_fail("ConfigPage was not created")
		_finish()
		return

	# Load a complete synthetic config. No real config/key/backend is touched.
	page.set("_connected", true)
	page.call("_apply_config", _fake_config_message())
	page.call("_update_key_hint")
	page.call("_update_buttons")
	await _settle(8)
	var dirty_label: StatusText = page.get("_dirty_label")
	_check(dirty_label != null, "persistent dirty indicator is missing")
	if dirty_label != null:
		_check(dirty_label.text == "所有修改已保存",
				"clean config should show saved state, got: " + dirty_label.text)
		_check(not bool(dirty_label.get_meta("config_dirty", true)),
				"clean config marked dirty")
	_check(_control_in_footer(page, dirty_label), "dirty indicator must stay in the fixed footer")

	await _audit(page, "wide")
	await _audit_exact_layout(page)
	await _audit_dirty_state(page)

	var footer: Control = _find_meta(page, "config_footer")
	var footer_before := footer.get_global_rect()
	var scroll: ScrollContainer = _find_meta(page, "config_scroll")
	scroll.scroll_vertical = 420
	await _settle(3)
	_check(footer.get_global_rect().is_equal_approx(footer_before),
			"footer moved when only the scroll content scrolled")
	scroll.scroll_vertical = 0
	await _settle(2)

	var merge_check: CheckBox = page.get("_merge_enabled_check")
	merge_check.button_pressed = true
	page.call("_update_buttons")
	await _settle(4)
	await _audit(page, "wide_merge_enabled")

	root.size = MINIMUM
	await _settle(10)
	await _audit(page, "minimum")
	_check(_same_row(_field_control(page, "api_access", "API 供应商"),
			_field_control(page, "api_access", "API 协议")),
			"provider/protocol must stay together at the minimum window")
	_check(_same_row(_field_control(page, "api_model", "模型"),
			_field_control(page, "api_model", "思考强度")),
			"model/reasoning must stay together at the minimum window")
	_check(_same_row(_field_control(page, "api_model", "模型"),
			page.get("_models_button")),
			"model/action row must remain on one line at the minimum window")
	_check(_same_row(page.get("_models_button"), page.get("_test_button")),
			"both model-row actions must stay on one line at the minimum window")
	_check(not _same_row(_field_control(page, "api_params", "总最大并发数"),
			_field_control(page, "api_params", "超时（秒）")),
			"over-long API parameter row must wrap at the minimum window")
	_check(_same_row(_field_control(page, "api_params", "超时（秒）"),
			_field_control(page, "api_params", "重试次数")),
			"wrapped API parameter should flow into the next row")
	_check(_expanded_beyond_requested(page, "api_params", "总最大并发数"),
			"narrow grid must enlarge a field to a larger 12-column span")
	_check(_same_row(_field_control(page, "translation_numeric", "单块最大字符"),
			_field_control(page, "translation_numeric", "单块最大段落"))
			and _same_row(_field_control(page, "translation_numeric", "上下文段落数"),
					_field_control(page, "translation_numeric", "翻译并发数")),
			"translation numeric options should balance into two rows at the minimum window")
	_check(not _same_row(_field_control(page, "translation_numeric", "单块最大段落"),
			_field_control(page, "translation_numeric", "上下文段落数")),
			"balanced translation rows are not separate")
	_check(not _same_row(_field_control(page, "translation_paths_a", "术语表路径"),
			_field_control(page, "translation_paths_a", "系列术语表")),
			"long path fields must wrap at the minimum window")
	await _check_long_status(page)

	root.size = WIDE
	await _settle(10)
	await _audit(page, "wide_resized_back")
	await _audit_exact_layout(page)

	# Model-dependent total-concurrency ceiling (flash 2000 / pro 400).
	var total_spin: SpinBox = page.get("_max_concurrency_spin")
	page.call("_setup_model_combo", "deepseek-flash")
	total_spin.value = 1500.0
	page.call("_update_total_concurrency_limit")
	_check(is_equal_approx(total_spin.max_value, 2000.0),
			"flash total concurrency maximum should be 2000")
	_check(is_equal_approx(total_spin.value, 1500.0),
			"valid flash total concurrency was clamped")
	page.call("_setup_model_combo", "deepseek-v4-pro")
	page.call("_update_total_concurrency_limit")
	_check(is_equal_approx(total_spin.max_value, 400.0),
			"pro total concurrency maximum should be 400")
	_check(is_equal_approx(total_spin.value, 400.0),
			"pro model switch did not clamp total concurrency")
	await _audit_elastic_form_grid()
	_finish()


func _fake_config_message() -> Dictionary:
	return {
		"type": "config_data",
		"has_key": true,
		"stored_key_states": {"deepseek": {"ok": true, "error": ""}},
		"env_var": "DEEPSEEK_API_KEY",
		"env_key": false,
		"env_key_providers": [],
		"providers": [{
			"id": "deepseek",
			"label": "DeepSeek",
			"protocol": "openai_chat",
			"base_url": "https://api.deepseek.com",
			"default_model": "deepseek-flash",
			"models": ["deepseek-flash", "deepseek-v4-pro"],
			"env_vars": ["DEEPSEEK_API_KEY"],
			"requires_api_key": true,
		}],
		"protocols": [{
			"id": "openai_chat",
			"label": "OpenAI Chat Completions",
		}],
		"filename_hint_defaults": {
			"cover": ["*cover*", "hyoushi"],
			"illustration": ["*fmatter*", "illust"],
			"toc": ["toc", "contents"],
			"copyright": ["copyright", "colophon"],
			"blank": ["blank"],
		},
		"config": {
			"api": {
				"provider": "deepseek",
				"protocol": "openai_chat",
				"base_url": "https://api.deepseek.com",
				"model": "deepseek-flash",
				"temperature": 0.35,
				"max_output_tokens": 65536,
				"max_concurrency": 256,
				"timeout_seconds": 180,
				"retries": 3,
				"max_retry_wait_seconds": 60,
				"reasoning_mode": "max",
				"reasoning_budget_tokens": 0,
			},
			"ocr": {"backend": "ndlocr48", "lanes": 1},
			"filename_hints": {
				"cover": ["*cover*", "hyoushi"],
				"illustration": ["*fmatter*", "illust"],
				"toc": ["toc", "contents"],
				"copyright": ["copyright", "colophon"],
				"blank": ["blank"],
			},
			"translation": {
				"max_source_chars": 9000,
				"max_blocks": 200,
				"concurrency": 64,
				"glossary_path": "",
				"series_glossary_path": "",
				"prompt_path": "",
				"style_notes_path": "",
				"extract_glossary": false,
				"context_paragraphs": 100,
			},
			"glossary_generation": {"enabled": true},
			"paragraph_merge": {
				"enabled": false,
				"api_source": "translation",
				"provider": "deepseek",
				"protocol": "openai_chat",
				"base_url": "https://api.deepseek.com",
				"model": "",
				"reasoning_mode": "high",
				"reasoning_budget_tokens": 0,
				"batch_blocks": 60,
				"concurrency": 64,
			},
			"runtime": {"log_keep": 20},
		},
	}


func _audit_dirty_state(page: Control) -> void:
	var dirty_label: StatusText = page.get("_dirty_label")
	if dirty_label == null:
		return
	var temp_spin: SpinBox = page.get("_temp_spin")
	var original_temperature := temp_spin.value
	temp_spin.value = original_temperature + 0.1
	await _settle(2)
	_check(dirty_label.text == "有未保存的修改",
			"editing a numeric field did not mark the form dirty: " + dirty_label.text)
	_check(dirty_label.tone == "warn" and bool(dirty_label.get_meta("config_dirty", false)),
			"dirty indicator must use warning tone and dirty metadata")
	temp_spin.value = original_temperature
	await _settle(2)
	_check(dirty_label.text == "所有修改已保存",
			"reverting a numeric field did not clear dirty state: " + dirty_label.text)

	var key_edit: LineEdit = page.get("_key_edit")
	key_edit.text = "sk-fake-unsaved-key"
	key_edit.text_changed.emit(key_edit.text)
	await _settle(2)
	_check(dirty_label.text == "有未保存的修改",
			"typing an unsaved API key did not mark the form dirty")
	_check(dirty_label.tooltip_text.contains("API Key"),
			"dirty tooltip should mention the unsaved API Key")
	key_edit.clear()
	key_edit.text_changed.emit(key_edit.text)
	await _settle(2)
	_check(dirty_label.text == "所有修改已保存",
			"clearing the unsaved API key did not clear dirty state")

	var merge_check: CheckBox = page.get("_merge_enabled_check")
	var original_merge := merge_check.button_pressed
	merge_check.button_pressed = not original_merge
	await _settle(2)
	_check(dirty_label.text == "有未保存的修改",
			"toggling a checkbox did not mark the form dirty")
	merge_check.button_pressed = original_merge
	await _settle(2)
	_check(dirty_label.text == "所有修改已保存",
			"restoring a checkbox did not clear dirty state")


func _audit(page: Control, label: String) -> void:
	var prefix := "[%s] " % label
	var window := Vector2(root.size) / root.content_scale_factor
	var scroll: ScrollContainer = _find_meta(page, "config_scroll")
	var content: Control = _find_meta(page, "config_content")
	var footer: Control = _find_meta(page, "config_footer")
	var title: Control = _find_meta(page, "config_title")
	if scroll == null or content == null or footer == null or title == null:
		_fail(prefix + "missing config layout metadata")
		return

	var page_rect := page.get_global_rect()
	var scroll_rect := scroll.get_global_rect()
	var content_rect := content.get_global_rect()
	var footer_rect := footer.get_global_rect()
	_check(page_rect.end.x <= window.x + EPS,
			prefix + "ConfigPage right edge exceeds viewport: " + str(page_rect))
	_check(scroll_rect.end.x <= window.x + EPS,
			prefix + "scroll right edge exceeds viewport: " + str(scroll_rect))
	_check(not scroll.get_h_scroll_bar().visible,
			prefix + "horizontal scrollbar must stay hidden")
	_check(content_rect.end.x <= scroll_rect.end.x + EPS,
			prefix + "content exceeds scroll viewport: " + str(content_rect))
	_check(content_rect.size.x > 0.0 and content_rect.size.x <= scroll_rect.size.x + EPS,
			prefix + "content width is invalid: " + str(content_rect.size.x))
	_check(not scroll.is_ancestor_of(footer),
			prefix + "footer must remain outside the ScrollContainer")
	_check(footer_rect.end.y <= page_rect.end.y + EPS and footer_rect.position.y >= scroll_rect.end.y,
			prefix + "footer overlaps or is clipped by scroll/page bounds")
	_check(footer_rect.size.y <= MAX_FOOTER_H + EPS,
			prefix + "footer became a tall multi-line block: " + str(footer_rect.size.y))

	var cards: Array = []
	for card in _with_meta(page, "config_card"):
		cards.append(card)
	cards.sort_custom(func(a: Control, b: Control) -> bool:
		return a.global_position.y < b.global_position.y)
	_check(cards.size() == EXPECTED_CARDS.size(),
			prefix + "expected 5 config cards, got %d" % cards.size())
	if not cards.is_empty():
		var first: Rect2 = cards[0].get_global_rect()
		var expected_width := page_rect.size.x - PAGE_MARGIN * 2.0 - PAGE_GUTTER
		_check(absf(first.size.x - expected_width) <= EPS,
				prefix + "unexpected card width: %.1f vs %.1f" % [first.size.x, expected_width])
		_check(first.end.x <= window.x + EPS, prefix + "card extends past viewport")
		_check(absf(title.global_position.x - first.position.x) <= EPS
				and absf(title.size.x - first.size.x) <= EPS,
				prefix + "title is not aligned with the card column")
		_check(absf(footer_rect.position.x - first.position.x) <= EPS
				and absf(footer_rect.size.x - first.size.x) <= EPS,
				prefix + "footer is not aligned with the card column")
		_check(absf(scroll_rect.position.x - first.position.x) <= EPS
				and absf(scroll_rect.size.x - first.size.x - PAGE_GUTTER) <= EPS,
				prefix + "scroll area does not reserve exactly one scrollbar gutter")
		for index in range(cards.size()):
			var card: Control = cards[index]
			var rect := card.get_global_rect()
			_check(absf(rect.position.x - first.position.x) <= EPS
					and absf(rect.size.x - first.size.x) <= EPS,
					prefix + "card widths/left edges are not uniform: %s" % str(rect))
			_check(str(card.get_meta("config_card")) == EXPECTED_CARDS[index],
					prefix + "card order or metadata changed")

	# Fixed footer: status on the left, compact actions adjacent and right-aligned.
	var actions: Dictionary = {}
	for node in _with_meta(page, "config_action"):
		actions[str(node.get_meta("config_action"))] = node
	_check(actions.has("save") and actions.has("restore"),
			prefix + "footer actions are missing")
	if actions.has("save") and actions.has("restore"):
		var save: Control = actions["save"]
		var restore: Control = actions["restore"]
		var sr := save.get_global_rect()
		var rr := restore.get_global_rect()
		_check(absf(sr.size.y - FOOTER_BUTTON_H) <= EPS
				and absf(rr.size.y - FOOTER_BUTTON_H) <= EPS,
				prefix + "footer action height is inconsistent")
		_check(absf(sr.position.y - rr.position.y) <= EPS and sr.position.x > rr.end.x,
				prefix + "footer actions are not on one row in restore/save order")
		_check(sr.size.x < 160.0 and rr.size.x < 160.0,
				prefix + "footer buttons are stretched beyond their content width")
		_check(sr.end.x <= window.x + EPS and rr.position.x >= footer_rect.position.x - EPS,
				prefix + "footer actions exceed footer bounds")
		_audit_footer_row(page, prefix)

	# Shared 12-column form grids.
	var grids: Array = _with_meta(page, "config_grid")
	_check(grids.size() == EXPECTED_FORM_GRIDS.size(),
			prefix + "expected %d form grids, got %d" % [EXPECTED_FORM_GRIDS.size(), grids.size()])
	var grid_names: Array = []
	for grid in grids:
		grid_names.append(str(grid.get_meta("config_grid_name", "")))
	grid_names.sort()
	var expected_names := EXPECTED_FORM_GRIDS.duplicate()
	expected_names.sort()
	_check(grid_names == expected_names,
			prefix + "form grid names changed: %s" % str(grid_names))
	for grid in grids:
		_audit_form_grid(grid, prefix + str(grid.get_meta("config_grid_name", "grid")) + " ")

	# Inline filename-filter rectangles keep their own fixed label column and
	# existing full-width input behavior.
	for field_label in ["封面词条", "插图词条", "目录词条", "版权词条", "空白/跳过词条"]:
		var hint_edit := _find_control_by_config_field(page, field_label)
		_check(hint_edit is LineEdit, prefix + "filename filter field missing: " + field_label)
		if hint_edit != null:
			_check(hint_edit.size.x > 500.0,
					prefix + "filename filter input should keep its existing full width: " + field_label)
			_check(absf(hint_edit.size.y - CONTROL_H) <= EPS,
					prefix + "filename filter input height changed: " + field_label)

	# Checkboxes must only be as wide as their icon + text, not the whole row.
	for node in _with_meta(page, "config_toggle"):
		var toggle: CheckBox = node
		var minimum := toggle.get_combined_minimum_size()
		_check(absf(toggle.size.x - minimum.x) <= EPS,
				prefix + "checkbox is wider than its clickable content: %s (%.1f vs %.1f)" % [
						toggle.text, toggle.size.x, minimum.x])
		_check((toggle.size_flags_horizontal & Control.SIZE_EXPAND) == 0,
				prefix + "checkbox still expands across the row: " + toggle.text)
		_check(toggle.size.x < cards[0].size.x - 200.0,
				prefix + "checkbox clickable area is unexpectedly row-wide: " + toggle.text)

	# No label may collide horizontally with its paired inline control.
	for wrapper in _with_meta(page, "config_label"):
		var label_node := wrapper as Label
		var row := label_node.get_parent()
		if row is HBoxContainer:
			var edit_control: Control = null
			for child in row.get_children():
				if child is Control and child != label_node:
					edit_control = child as Control
					break
			if edit_control != null:
				_check(label_node.get_global_rect().end.x <= edit_control.global_position.x + EPS,
						prefix + "inline label collides with control: " + label_node.text)

	# Every visible control fits the window horizontally and its minimum size.
	var counted := 0
	for node in _visible_controls(page):
		counted += 1
		var control: Control = node
		var rect := control.get_global_rect()
		_check(rect.position.x >= -EPS and rect.end.x <= window.x + EPS,
				prefix + "visible control exceeds window: %s[%s] %s" % [
						node.name, node.get_class(), str(rect)])
		var minimum := control.get_combined_minimum_size()
		_check(minimum.x <= rect.size.x + EPS and minimum.y <= rect.size.y + EPS,
				prefix + "control is smaller than its minimum size: %s[%s] %s < %s" % [
						node.name, node.get_class(), str(rect.size), str(minimum)])
	_check(counted >= 100, prefix + "too few visible controls audited: %d" % counted)

	# Unchanged theme invariant: checkbox states stay transparent.
	var theme := root.theme
	if theme == null:
		_fail(prefix + "root theme is missing")
	else:
		for state in ["normal", "hover", "pressed", "hover_pressed", "disabled"]:
			var box := theme.get_stylebox(state, "CheckBox")
			_check(box is StyleBoxEmpty,
					prefix + "CheckBox %s style must stay transparent" % state)

	# The persistent indication must avoid real content fields named differently.
	for node in _with_meta(page, "config_label"):
		_check(str((node as Label).text) != "API 地址",
				prefix + "API address field must not be shown")
	print("[config-layout] audit %s cards=%d grids=%d controls=%d checks=%d" % [
			label, cards.size(), grids.size(), counted, checks])


func _audit_form_grid(grid: FormGrid, prefix: String) -> void:
	var gap := float(ThemePalette.FORM_GRID_H_GAP)
	var vgap := float(ThemePalette.FORM_GRID_V_GAP)
	var column_width := (grid.size.x - gap * 11.0) / 12.0
	var entries: Array = []
	for child in grid.get_children():
		if child is Control and (child as Control).visible:
			entries.append(child)
	var expected_by_id: Dictionary = {}
	var row_y := grid.global_position.y
	for row in _expected_form_rows(entries, grid.size.x):
		var row_height := 0.0
		for item in row:
			var row_field: SettingRow = item["control"] as SettingRow
			expected_by_id[row_field.get_instance_id()] = {
				"x": grid.global_position.x
						+ float(int(item["column"])) * (column_width + gap),
				"width": _cell_width(int(item["span"]), column_width, gap),
				"y": row_y,
			}
			row_height = maxf(row_height, row_field.get_combined_minimum_size().y)
		row_y += row_height + vgap
	var checked_fields := 0
	for entry in entries:
		var field: SettingRow = entry as SettingRow
		if field == null:
			_fail(prefix + "form grid contains a non-SettingRow child")
			continue
		if not expected_by_id.has(field.get_instance_id()):
			_fail(prefix + "field is missing from expected grid layout")
			continue
		var expected: Dictionary = expected_by_id[field.get_instance_id()]
		var expected_x := float(expected["x"])
		var expected_width := float(expected["width"])
		var expected_y := float(expected["y"])
		_check(absf(field.global_position.x - expected_x) <= EPS,
				prefix + "field is off its 12-column left edge: %s" % str(field.global_position))
		_check(absf(field.size.x - expected_width) <= EPS,
				prefix + "field does not span its columns: %.1f vs %.1f" % [field.size.x, expected_width])
		_check(absf(field.global_position.y - expected_y) <= EPS,
				prefix + "field is off its wrapped row: %.1f vs %.1f" % [field.global_position.y, expected_y])
		var label_node: Control = field.get("label")
		var control: Control = field.get("control")
		_check(control != null, prefix + "setting row lacks its control")
		if control == null:
			continue
		if label_node != null:
			var label_text := (label_node as Label).text
			_check(absf(label_node.global_position.x - field.global_position.x) <= EPS,
					prefix + "field label is not at the field/column left edge: " + label_text)
			var label_center := label_node.global_position.y + label_node.size.y * 0.5
			var control_center := control.global_position.y + control.size.y * 0.5
			_check(absf(label_center - control_center) <= EPS,
					prefix + "field label was moved off the control row: " + label_text)
			_check(absf(control.global_position.x
					- (label_node.get_global_rect().end.x + ThemePalette.FORM_FIELD_GAP)) <= EPS,
					prefix + "inline control is not directly after its label: " + label_text)
		else:
			_check(absf(control.global_position.x - field.global_position.x) <= EPS,
					prefix + "unlabelled control is not at the field/column left edge")
		_check(control.get_global_rect().end.x <= field.get_global_rect().end.x + EPS,
				prefix + "control exceeds its grid cell: " + str(control.get_global_rect()))
		var control_min := control.get_combined_minimum_size()
		_check(absf(control.size.x - control_min.x) <= EPS,
				prefix + "control is stretched wider than its minimum: %.1f vs %.1f (%s)" % [
						control.size.x, control_min.x, str(control.get_meta("config_field", ""))])
		if control is LineEdit or control is OptionButton or control is SpinBox \
				or control is Button:
			_check(absf(control.size.y - CONTROL_H) <= EPS,
					prefix + "control height did not stay on the shared size")
		checked_fields += 1
	_check(checked_fields == entries.size(), prefix + "not all form fields were audited")


func _audit_exact_layout(page: Control) -> void:
	# Provider and protocol share one row at the target width.
	var provider := _field_control(page, "api_access", "API 供应商")
	var protocol := _field_control(page, "api_access", "API 协议")
	_check(provider != null and protocol != null, "provider/protocol controls are missing")
	if provider != null and protocol != null:
		_check(_same_row(provider, protocol), "provider and protocol must share a row")
		_check(protocol.global_position.x > provider.global_position.x + provider.size.x,
				"provider/protocol overlap")
		_check(provider.size.x < 160.0 and protocol.size.x < 320.0,
				"provider/protocol combo boxes are over-wide")

	# API Key input, save and clear buttons are adjacent on one inline row.
	var key_edit: LineEdit = page.get("_key_edit")
	var save_key: Button = page.get("_key_save_button")
	var clear_key: Button = page.get("_key_clear_button")
	var key_row: HBoxContainer = page.get("_key_actions_row")
	_check(key_edit != null and save_key != null and clear_key != null and key_row != null,
			"API key controls are missing")
	if key_edit != null and save_key != null and clear_key != null and key_row != null:
		var key_field := _field_for_label(page, "api_key", "API Key")
		_check(key_field != null, "API Key field is not on the api_key grid")
		if key_field != null:
			_check(key_field.get("control") == key_row,
					"API Key field does not use the adjacent action row")
		_check(key_edit.get_parent() == key_row and save_key.get_parent() == key_row
				and clear_key.get_parent() == key_row,
				"key input and actions do not share the same HBox row")
		_check(_same_row(key_edit, save_key) and _same_row(key_edit, clear_key),
				"save/clear key buttons are not on the API Key input row")
		_check(clear_key.visible, "clear-key button should be visible for a stored key")
		_check(key_edit.global_position.x < save_key.global_position.x
				and save_key.global_position.x < clear_key.global_position.x,
				"key row order must be input → save → clear")
		_check(absf(save_key.global_position.x - key_edit.get_global_rect().end.x
				- ThemePalette.FORM_FIELD_GAP) <= EPS,
				"save-key button is not adjacent to the API Key input")
		_check(absf(clear_key.global_position.x - save_key.get_global_rect().end.x
				- ThemePalette.FORM_FIELD_GAP) <= EPS,
				"clear-key button is not adjacent to the save-key button")
		_check(key_edit.size.x <= ThemePalette.FORM_TEXT_MIN_W + EPS,
				"API Key input is wider than its intended minimum")
		_check(save_key.size.x < 160.0 and clear_key.size.x < 200.0,
				"API key action buttons are stretched")

	# OCR refresh/prepare actions are adjacent, left aligned, and not grid-spaced.
	var refresh_ocr: Button = page.get("_refresh_ocr_button")
	var prepare_ocr: Button = page.get("_prepare_ocr_button")
	var ocr_row: HBoxContainer = page.get("_ocr_actions_row")
	var ocr_status: Control = page.get("_ocr_env_status")
	_check(refresh_ocr != null and prepare_ocr != null and ocr_row != null,
			"OCR environment action row is missing")
	if refresh_ocr != null and prepare_ocr != null and ocr_row != null:
		_check(refresh_ocr.get_parent() == ocr_row and prepare_ocr.get_parent() == ocr_row,
				"OCR action buttons do not share the same HBox row")
		_check(_same_row(refresh_ocr, prepare_ocr),
				"OCR refresh/prepare buttons are not on one row")
		_check(refresh_ocr.global_position.x < prepare_ocr.global_position.x,
				"OCR row order must be refresh → prepare")
		_check(absf(prepare_ocr.global_position.x
				- refresh_ocr.get_global_rect().end.x
				- ThemePalette.FORM_FIELD_GAP) <= EPS,
				"OCR refresh/prepare buttons are not immediately adjacent")
		_check(ocr_row.alignment == BoxContainer.ALIGNMENT_BEGIN,
				"OCR action row is not left aligned")
		if ocr_status != null:
			_check(absf(ocr_row.global_position.x - ocr_status.global_position.x) <= EPS,
					"OCR action row is not left aligned to the OCR card content")
		_check(not (refresh_ocr.get_parent() is ActionButtonGrid)
				and not (prepare_ocr.get_parent() is ActionButtonGrid),
				"OCR actions should not use the action-button grid")

	# Model, reasoning, fetch models and test connection share one row, in order.
	var model_control := _field_control(page, "api_model", "模型")
	var reasoning := _field_control(page, "api_model", "思考强度")
	var list_models: Button = page.get("_models_button")
	var test_connection: Button = page.get("_test_button")
	_check(model_control != null and reasoning != null and list_models != null and test_connection != null,
			"model/reasoning/API action row is incomplete")
	if model_control != null and reasoning != null and list_models != null and test_connection != null:
		for control in [model_control, reasoning, list_models, test_connection]:
			_check(_same_row(model_control, control),
					"model/reasoning/actions must share one row: " + str(control))
		_check(model_control.global_position.x < reasoning.global_position.x
				and reasoning.global_position.x < list_models.global_position.x
				and list_models.global_position.x < test_connection.global_position.x,
				"model row is not in 模型 → 思考强度 → 获取模型 → 测试连接 order")
		_check(list_models.size.x < 160.0 and test_connection.size.x < 160.0,
				"model-row action buttons are stretched")

	# First four API parameters share row one; retry settings share row two.
	var api_first := [
		_field_control(page, "api_params", "总最大并发数"),
		_field_control(page, "api_params", "温度"),
		_field_control(page, "api_params", "最大输出"),
		_field_control(page, "api_params", "超时（秒）"),
	]
	var api_second := [
		_field_control(page, "api_params", "重试次数"),
		_field_control(page, "api_params", "最大重试等待（秒）"),
	]
	_check(_all_non_null(api_first) and _all_non_null(api_second),
			"API parameter fields are missing")
	if _all_non_null(api_first) and _all_non_null(api_second):
		_check(_same_row(api_first[0], api_first[1])
				and _same_row(api_first[0], api_first[2])
				and _same_row(api_first[0], api_first[3]),
				"the first four API parameters must share one row")
		_check(_same_row(api_second[0], api_second[1]),
				"retry count and retry wait must share the second row")
		_check(api_second[0].global_position.y > api_first[0].global_position.y + EPS,
				"retry settings are not on the second row")
		_check(api_first[0].global_position.x < api_first[1].global_position.x
				and api_first[1].global_position.x < api_first[2].global_position.x
				and api_first[2].global_position.x < api_first[3].global_position.x,
				"first four API parameters are out of order")

	# Translation numeric options are reordered and share one row.
	var translation_names := ["单块最大字符", "单块最大段落", "上下文段落数", "翻译并发数"]
	var translation_controls: Array = []
	for name in translation_names:
		translation_controls.append(_field_control(page, "translation_numeric", name))
	_check(_all_non_null(translation_controls), "translation numeric fields are missing")
	if _all_non_null(translation_controls):
		for index in range(1, translation_controls.size()):
			_check(_same_row(translation_controls[0], translation_controls[index]),
					"translation numeric options must share one row")
			_check(translation_controls[index - 1].global_position.x
					< translation_controls[index].global_position.x,
					"translation numeric option order is wrong")
	var translation_grid := _grid_by_name(page, "translation_numeric")
	if translation_grid != null:
		var labels: Array = []
		for child in translation_grid.get_children():
			if child is SettingRow:
				labels.append(str(child.get_meta("config_form_field", "")))
		_check(labels == translation_names,
				"translation numeric order must be 单块最大字符/单块最大段落/上下文段落数/翻译并发数, got %s" % str(labels))


func _check_long_status(page: Control) -> void:
	var footer: Control = _find_meta(page, "config_footer")
	var status: Label = page.get("_status")
	var height_before := footer.size.y
	var long_text := "配置已在其他窗口更新；本页仍有未保存的修改，因此没有覆盖当前表单。请先确认要保留哪一份配置。"
	page.call("_set_status", long_text, "warn")
	await _settle(4)
	_check(status.text == long_text and status.tooltip_text == long_text,
			"long status lost its full text/tooltip")
	_check(absf(footer.size.y - height_before) <= EPS,
			"long status must not increase the fixed footer height")
	_check(footer.get_global_rect().end.x <= float(root.size.x) + EPS,
			"long status pushes the footer outside the window")
	var save: Button = page.get("_save_button")
	var restore: Button = page.get("_restore_button")
	_check(absf(save.global_position.y - restore.global_position.y) <= EPS,
			"long status misaligns footer buttons")
	_check(save.get_global_rect().end.x <= footer.get_global_rect().end.x + EPS,
			"long status pushes footer buttons outside the footer")
	page.call("_set_status", "", "idle")
	await _settle(2)


func _audit_footer_row(page: Control, prefix: String) -> void:
	var row: Control = _find_meta(page, "config_footer_actions")
	var footer: Control = _find_meta(page, "config_footer")
	var restore: Button = page.get("_restore_button")
	var save: Button = page.get("_save_button")
	var status_area: Control = _find_meta(page, "config_footer_status_area")
	if row == null or footer == null or restore == null or save == null:
		_fail(prefix + "footer actions row is incomplete")
		return
	_check(row is HBoxContainer, prefix + "footer actions must be a plain HBox row")
	_check(restore.get_parent() == row and save.get_parent() == row,
			prefix + "footer actions do not belong to the footer HBox")
	_check(restore.global_position.x < save.global_position.x
			and _same_row(restore, save),
			prefix + "footer actions are not side by side")
	_check(absf(save.global_position.x - restore.get_global_rect().end.x
			- ThemePalette.SEP_BOX) <= EPS,
			prefix + "footer actions are not adjacent")
	_check(absf(save.size.x - save.get_combined_minimum_size().x) <= EPS
			and absf(restore.size.x - restore.get_combined_minimum_size().x) <= EPS,
			prefix + "footer actions are stretched beyond their content width")
	var inner_right := footer.get_global_rect().end.x - float(ThemePalette.PAD_PANEL)
	_check(absf(save.get_global_rect().end.x - inner_right) <= EPS,
			prefix + "save button is not right-aligned to the footer content edge: %.1f vs %.1f" % [
					save.get_global_rect().end.x, inner_right])
	if status_area != null:
		_check((status_area.size_flags_horizontal & Control.SIZE_EXPAND) != 0,
				prefix + "footer status area must consume the left remaining width")
		_check(absf(restore.global_position.x
				- status_area.get_global_rect().end.x
				- ThemePalette.SEP_BOX) <= EPS,
				prefix + "footer actions are not adjacent to the status area")
	_check(not (row is ActionButtonGrid)
			and not (restore.get_parent() is ActionButtonGrid)
			and not (save.get_parent() is ActionButtonGrid),
			prefix + "footer actions should not use the 12-column action grid")


func _grid_by_name(page: Control, grid_name: String) -> FormGrid:
	for grid in _with_meta(page, "config_grid"):
		if str(grid.get_meta("config_grid_name", "")) == grid_name:
			return grid as FormGrid
	return null


func _effective_span_for_field(field: SettingRow, column_width: float) -> int:
	var gap := float(ThemePalette.FORM_GRID_H_GAP)
	var span := int(field.get_meta("column_span", FormGrid.COLUMNS))
	var minimum_width := field.get_combined_minimum_size().x
	while span < FormGrid.COLUMNS \
			and _cell_width(span, column_width, gap) + 0.01 < minimum_width:
		span += 1
	return span


func _expected_flow_rows(entries: Array, column_width: float) -> Array:
	var rows: Array = []
	var row: Array = []
	var cursor := 0
	for entry in entries:
		var field: SettingRow = entry as SettingRow
		var span := _effective_span_for_field(field, column_width)
		if cursor > 0 and cursor + span > FormGrid.COLUMNS:
			rows.append(row)
			row = []
			cursor = 0
		row.append({"control": field, "span": span, "column": cursor})
		cursor += span
	if not row.is_empty():
		rows.append(row)
	return rows


func _expected_grouped_rows(entries: Array, column_width: float, group_size: int) -> Array:
	var rows: Array = []
	var index := 0
	while index < entries.size():
		var row: Array = []
		var cursor := 0
		for _item in range(group_size):
			if index >= entries.size():
				break
			var field: SettingRow = entries[index] as SettingRow
			var span := _effective_span_for_field(field, column_width)
			if cursor + span > FormGrid.COLUMNS:
				return []
			row.append({"control": field, "span": span, "column": cursor})
			cursor += span
			index += 1
		rows.append(row)
	return rows


func _expected_form_rows(entries: Array, total_width: float) -> Array:
	var gap := float(ThemePalette.FORM_GRID_H_GAP)
	var column_width := (total_width - gap * 11.0) / 12.0
	var flow := _expected_flow_rows(entries, column_width)
	if flow.size() < 2 or (flow[flow.size() - 1] as Array).size() != 1:
		return flow
	var count := entries.size()
	if count < 4 or count % 2 != 0:
		return flow
	var group_size := int(count / 2.0)
	while group_size >= 2:
		if count % group_size == 0:
			var grouped := _expected_grouped_rows(entries, column_width, group_size)
			if not grouped.is_empty():
				return grouped
		group_size -= 1
	return flow


func _expanded_beyond_requested(page: Control, grid_name: String, field_label: String) -> bool:
	var grid := _grid_by_name(page, grid_name)
	var field := _field_for_label(page, grid_name, field_label)
	if grid == null or field == null:
		return false
	var gap := float(ThemePalette.FORM_GRID_H_GAP)
	var column_width := (grid.size.x - gap * 11.0) / 12.0
	var requested := int(field.get_meta("column_span", FormGrid.COLUMNS))
	return field.size.x > _cell_width(requested, column_width, gap) + EPS


func _audit_elastic_form_grid() -> void:
	var host := Control.new()
	host.mouse_filter = Control.MOUSE_FILTER_IGNORE
	host.size = Vector2(1700.0, 260.0)
	root.add_child(host)
	var grid := FormGrid.new()
	grid.position = Vector2.ZERO
	host.add_child(grid)
	for spec in [
		["选项", 700.0],
		["其他", 100.0],
	]:
		var control := Control.new()
		control.custom_minimum_size = Vector2(float(spec[1]), CONTROL_H)
		control.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
		var field := SettingRow.new(str(spec[0]), control, "", SettingRow.Layout.INLINE)
		field.set_meta("column_span", 6)
		grid.add_child(field)

	await _settle(4)
	grid.size = Vector2(1000.0, 180.0)
	await _settle(6)
	var gap := float(ThemePalette.FORM_GRID_H_GAP)
	var narrow_col := (1000.0 - gap * 11.0) / 12.0
	var first: SettingRow = grid.get_child(0) as SettingRow
	var second: SettingRow = grid.get_child(1) as SettingRow
	_check(absf(first.size.x - _cell_width(9, narrow_col, gap)) <= EPS,
			"synthetic 6/12 field should expand to 9/12 when its content needs it: %.1f vs %.1f" % [
					first.size.x, _cell_width(9, narrow_col, gap)])
	_check(second.global_position.y > first.global_position.y + EPS,
			"the following 6/12 field should wrap after a 9/12 expansion")

	grid.size = Vector2(1600.0, 180.0)
	await _settle(6)
	var wide_col := (1600.0 - gap * 11.0) / 12.0
	_check(absf(first.size.x - _cell_width(6, wide_col, gap)) <= EPS,
			"the same field should return to its requested 6/12 span when it fits")
	_check(absf(second.global_position.y - first.global_position.y) <= EPS,
			"both 6/12 fields should share a row again at the wider size")
	_check(absf(second.global_position.x
			- (grid.global_position.x + 6.0 * (wide_col + gap))) <= EPS,
			"wrapped field did not return to the 6/12 column origin")
	host.queue_free()
	await _settle(3)


func _field_control(page: Control, grid_name: String, field_label: String) -> Control:
	var field := _field_for_label(page, grid_name, field_label)
	if field == null:
		return null
	return field.get("control") as Control


func _field_for_label(page: Control, grid_name: String, field_label: String) -> SettingRow:
	var grid := _grid_by_name(page, grid_name)
	if grid == null:
		return null
	for child in grid.get_children():
		if child is SettingRow \
				and str(child.get_meta("config_form_field", "")) == field_label:
			return child as SettingRow
	return null


func _find_control_by_config_field(node: Node, field_label: String) -> Control:
	if node is Control and str(node.get_meta("config_field", "")) == field_label:
		return node as Control
	for child in node.get_children():
		var hit := _find_control_by_config_field(child, field_label)
		if hit != null:
			return hit
	return null


func _all_non_null(items: Array) -> bool:
	for item in items:
		if item == null:
			return false
	return true


func _same_row(a: Control, b: Control) -> bool:
	if a == null or b == null:
		return false
	return absf(a.global_position.y - b.global_position.y) <= EPS


func _cell_width(span: int, column_width: float, gap: float) -> float:
	return float(span) * column_width + float(span - 1) * gap


func _control_in_footer(page: Control, control: Control) -> bool:
	var footer: Control = _find_meta(page, "config_footer")
	return footer != null and control != null and footer.is_ancestor_of(control)


func _find_meta(node: Node, key: String) -> Control:
	if node is Control and node.has_meta(key):
		return node as Control
	for child in node.get_children():
		var hit := _find_meta(child, key)
		if hit != null:
			return hit
	return null


func _with_meta(node: Node, key: String) -> Array:
	var result: Array = []
	if node.has_meta(key) and node is Control and node.is_visible_in_tree():
		result.append(node)
	for child in node.get_children():
		result.append_array(_with_meta(child, key))
	return result


func _visible_controls(node: Node) -> Array:
	var result: Array = []
	if node is Control:
		if not node.is_visible_in_tree():
			return result
		result.append(node)
	for child in node.get_children():
		result.append_array(_visible_controls(child))
	return result


func _settle(frames: int = 6) -> void:
	for _i in range(frames):
		await process_frame


func _check(condition: bool, message: String) -> void:
	checks += 1
	if not condition:
		_fail(message)


func _fail(message: String) -> void:
	failures.append(message)


func _finish() -> void:
	if failures.is_empty():
		print("[config-layout] PASS checks=%d" % checks)
		quit(0)
	else:
		for failure in failures:
			printerr("[config-layout] FAIL: " + failure)
		print("[config-layout] FAILED failures=%d checks=%d" % [failures.size(), checks])
		quit(1)
