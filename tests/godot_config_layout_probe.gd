extends SceneTree
## Headless geometry regression probe for the config page.
##
## Run from the repository root:
##   Godot_console.exe --headless --path godot_gui --script tests/godot_config_layout_probe.gd -- \
##       --no-backend-autostart --reset-window --ui-scale=1.0
##
## This is intentionally a plain SceneTree script (not collected by unittest
## discovery). tests/test_godot_ui.py runs it and asserts the process exit code.

const WIDE := Vector2i(1600, 1200)
const MINIMUM := Vector2i(1024, 640)
const EPS := 0.51
const CONTENT_MAX_W := 1000.0
const CONTROL_H := 32.0
const SHORT_COMBO_W := 320.0
const SPIN_W := 160.0
const NUMERIC_COL_GAP := 24.0
const FOOTER_BUTTON := Vector2(160.0, 36.0)
const EXPECTED_CARDS := ["api", "filename_hints", "ocr", "translation", "paragraph_merge"]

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

	# Exercise the editable/connected state without loading a real backend.
	page.set("_connected", true)
	page.call("_update_key_hint")
	page.call("_update_buttons")
	await _settle(4)
	await _audit(page, "wide_connected")

	var merge_check: CheckBox = page.get("_merge_enabled_check")
	merge_check.button_pressed = true
	page.call("_update_buttons")
	await _settle(4)
	await _audit(page, "wide_merge_enabled")

	var footer: Control = _find_meta(page, "config_footer")
	var footer_before := footer.get_global_rect()
	var scroll: ScrollContainer = _find_meta(page, "config_scroll")
	scroll.scroll_vertical = 420
	await _settle(3)
	_check(footer.get_global_rect().is_equal_approx(footer_before),
			"footer moved when only the scroll content scrolled")
	scroll.scroll_vertical = 0
	await _settle(2)

	root.size = MINIMUM
	await _settle(10)
	await _audit(page, "minimum_merge_enabled")
	await _check_long_status(page)

	root.size = WIDE
	await _settle(10)
	await _audit(page, "wide_resized_back")

	# Model-dependent total-concurrency ceiling (flash 2000 / pro 400): switching
	# models lowers the SpinBox maximum and clamps an out-of-range value.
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
	_finish()


func _finish() -> void:
	if failures.is_empty():
		print("[config-layout] PASS checks=%d" % checks)
		quit(0)
	else:
		for failure in failures:
			printerr("[config-layout] FAIL: " + failure)
		print("[config-layout] FAILED failures=%d checks=%d" % [failures.size(), checks])
		quit(1)


func _fail(message: String) -> void:
	failures.append(message)


func _check(condition: bool, message: String) -> void:
	checks += 1
	if not condition:
		_fail(message)


func _settle(frames: int = 6) -> void:
	for _i in range(frames):
		await process_frame


func _audit(page: Control, label: String) -> void:
	var prefix := "[%s] " % label
	var window := Vector2(root.size)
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
	_check(footer_rect.size.y <= 64.0 + EPS,
			prefix + "footer became a tall multi-line block: " + str(footer_rect.size.y))

	# ---- All cards share one centered column and the title/footer align to it.
	var cards: Array = []
	for card in _with_meta(page, "config_card"):
		cards.append(card)
	cards.sort_custom(func(a: Control, b: Control) -> bool:
		return a.global_position.y < b.global_position.y)
	_check(cards.size() == EXPECTED_CARDS.size(),
			prefix + "expected 5 config cards, got %d" % cards.size())
	if not cards.is_empty():
		var first: Rect2 = cards[0].get_global_rect()
		var expected_width := minf(CONTENT_MAX_W, page_rect.size.x - 44.0)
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
				and absf(scroll_rect.size.x - first.size.x - 12.0) <= EPS,
				prefix + "scroll area does not reserve exactly one scrollbar gutter")
		for index in range(cards.size()):
			var card: Control = cards[index]
			var rect := card.get_global_rect()
			_check(absf(rect.position.x - first.position.x) <= EPS
					and absf(rect.size.x - first.size.x) <= EPS,
					prefix + "card widths/left edges are not uniform: %s" % str(rect))
			_check(str(card.get_meta("config_card")) == EXPECTED_CARDS[index],
					prefix + "card order or metadata changed")
		_check(footer_rect.position.y >= scroll_rect.end.y + 8.0 - EPS,
				prefix + "footer is not separated from the scroll area")

	# ---- Footer: right-aligned, equal-height actions; fixed-size status slot.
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
		_check(sr.size.is_equal_approx(FOOTER_BUTTON) and rr.size.is_equal_approx(FOOTER_BUTTON),
				prefix + "footer action size is inconsistent")
		_check(absf(sr.position.y - rr.position.y) <= EPS and sr.position.x > rr.end.x,
				prefix + "footer actions are not on one row in restore/save order")
		_check(footer_rect.end.x - sr.end.x <= 16.0 + EPS,
				prefix + "save button is not right-aligned inside the footer")
		_check(sr.end.x <= window.x + EPS and rr.position.x >= footer_rect.position.x - EPS,
				prefix + "footer actions exceed footer bounds")

	# ---- Fixed two-column numeric grid: every row/column has the same geometry.
	var grids: Array = _with_meta(page, "config_grid")
	_check(grids.size() == 5, prefix + "expected 5 numeric grids, got %d" % grids.size())
	var column_xs: Array = []
	var column_width := -1.0
	for grid in grids:
		_check(grid.columns == 2 and int(grid.get_meta("config_grid_columns", 0)) == 2,
				prefix + "numeric grid must be fixed at 2 columns")
		_check(grid.get_theme_constant("h_separation") == int(NUMERIC_COL_GAP),
				prefix + "numeric grid horizontal gap changed")
		var cells: Array = []
		for child in grid.get_children():
			if child is Control and child.is_visible_in_tree():
				cells.append(child)
		_check(cells.size() % 2 == 0 and cells.size() >= 2,
				prefix + "numeric grid has an odd/invalid number of cells")
		if cells.size() < 2:
			continue
		var cell_w: float = (cells[0] as Control).size.x
		if column_width < 0.0:
			column_width = cell_w
		_check(absf(cell_w - column_width) <= EPS,
				prefix + "numeric column widths differ between rows/grids: %.1f vs %.1f" % [cell_w, column_width])
		for i in range(cells.size()):
			var cell: Control = cells[i]
			var expected_x: float = grid.global_position.x + float(i % 2) * (column_width + NUMERIC_COL_GAP)
			_check(absf(cell.global_position.x - expected_x) <= EPS,
					prefix + "numeric cell is not on the shared column grid: " + str(cell.global_position.x))
			if not cell.has_meta("config_grid_spacer"):
				var spin := _first_of_class(cell, "SpinBox")
				_check(spin != null, prefix + "numeric cell is missing its SpinBox")
				if spin != null:
					_check(spin.size.is_equal_approx(Vector2(SPIN_W, CONTROL_H)),
							prefix + "SpinBox size changed: " + str(spin.size))
					_check(absf(spin.global_position.x - (cell.global_position.x + 180.0)) <= EPS,
							prefix + "SpinBox x is not aligned to the shared control edge")

	# ---- Short combos, long edits, and checkboxes all originate from one x.
	var field_labels: Array = _with_meta(page, "config_label")
	var label_xs: Array = []
	for node in field_labels:
		var x: float = (node as Control).global_position.x
		if not label_xs.has(x):
			label_xs.append(x)
	label_xs.sort()
	_check(label_xs.size() == 2,
			prefix + "labelled fields do not use exactly two shared label columns: " + str(label_xs))
	if not cards.is_empty() and not label_xs.is_empty():
		var card_rect: Rect2 = (cards[0] as Control).get_global_rect()
		var control_x: float = card_rect.position.x + 12.0 + 180.0
		_check(absf(float(label_xs[0]) - (card_rect.position.x + 12.0)) <= EPS,
				prefix + "first label column is not aligned to card content")
		var visible_options := 0
		var visible_edits := 0
		for node in _visible_controls(page):
			if node is OptionButton:
				visible_options += 1
				_check(node.size.is_equal_approx(Vector2(SHORT_COMBO_W, CONTROL_H)),
						prefix + "short OptionButton size changed: %s (%s)" % [
								str(node.size), str(node.get_meta("config_field", node.get("text")))])
				_check(absf(node.global_position.x - control_x) <= EPS,
						prefix + "short OptionButton starts off the shared control edge")
			elif node is LineEdit:
				visible_edits += 1
				_check(absf(node.size.y - CONTROL_H) <= EPS,
						prefix + "LineEdit height changed: " + str(node.size.y))
				_check(absf(node.global_position.x - control_x) <= EPS,
						prefix + "LineEdit starts off the shared control edge")
				_check(node.get_global_rect().end.x <= card_rect.end.x - 12.0 + EPS,
						prefix + "LineEdit exceeds card content: " + str(node.get_global_rect()))
		_check(visible_options == 6, prefix + "expected 6 visible OptionButtons, got %d" % visible_options)
		_check(visible_edits >= 12, prefix + "expected at least 12 visible LineEdits, got %d" % visible_edits)
		for node in _with_meta(page, "config_action"):
			var action_rect: Rect2 = (node as Control).get_global_rect()
			if action_rect.position.y < footer_rect.position.y:
				_check(node.size.y >= CONTROL_H - EPS and node.size.y <= CONTROL_H + EPS,
						prefix + "in-card action height changed: " + str(node.size))
		for node in _with_meta(page, "config_toggle"):
			var toggle: Control = node
			_check(absf(toggle.size.y - CONTROL_H) <= EPS,
					prefix + "CheckBox height changed: " + str(toggle.size))
			_check(toggle.get_global_rect().end.x <= card_rect.end.x - 12.0 + EPS,
					prefix + "CheckBox exceeds card content: " + str(toggle.get_global_rect()))

	# ---- No label may collide horizontally with its paired control.
	for wrapper in _with_meta(page, "config_field"):
		if not (wrapper is HBoxContainer) or wrapper.get_child_count() < 2:
			continue
		var first: Control = wrapper.get_child(0)
		var second: Control = wrapper.get_child(1)
		if first is Label and second != null and second.visible:
			_check(first.get_global_rect().end.x <= second.global_position.x + EPS,
					prefix + "label collides with control in field %s" % str(wrapper.get_meta("config_field")))

	# ---- Every visible control fits the window horizontally and its minimum size.
	var counted := 0
	for node in _visible_controls(page):
		counted += 1
		var control: Control = node
		var rect := control.get_global_rect()
		_check(rect.position.x >= -EPS and rect.end.x <= window.x + EPS,
				prefix + "visible control exceeds window: %s[%s] %s" % [node.name, node.get_class(), str(rect)])
		var minimum := control.get_combined_minimum_size()
		_check(minimum.x <= rect.size.x + EPS and minimum.y <= rect.size.y + EPS,
				prefix + "control is smaller than its minimum size: %s[%s] %s < %s" % [
						node.name, node.get_class(), str(rect.size), str(minimum)])
	_check(counted >= 150, prefix + "too few visible controls audited: %d" % counted)

	# ---- The global theme must keep checkboxes flat in every state.
	var theme := root.theme
	if theme == null:
		_fail(prefix + "root theme is missing")
	else:
		for state in ["normal", "hover", "pressed", "hover_pressed", "disabled"]:
			var box := theme.get_stylebox(state, "CheckBox")
			_check(box is StyleBoxEmpty,
					prefix + "CheckBox %s style must stay transparent (not a button bar)" % state)
		_check(theme.get_stylebox("read_only", "LineEdit") is StyleBoxFlat,
				prefix + "read-only LineEdit theme style is missing")

	print("[config-layout] audit %s cards=%d grids=%d controls=%d checks=%d" % [
			label, cards.size(), grids.size(), counted, checks])


func _check_long_status(page: Control) -> void:
	var footer: Control = _find_meta(page, "config_footer")
	var status: Label = page.get("_status")
	var long_text := "配置已在其他窗口更新；本页仍有未保存的修改，因此没有覆盖当前表单。请先确认要保留哪一份配置。"
	page.call("_set_status", long_text, "warn")
	await _settle(4)
	_check(status.text == long_text and status.tooltip_text == long_text,
			"long status lost its full text/tooltip")
	_check(footer.size.y <= 64.0 + EPS,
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


func _first_of_class(node: Node, type_name: String) -> Control:
	if node.is_class(type_name) and node is Control:
		return node as Control
	for child in node.get_children():
		var hit := _first_of_class(child, type_name)
		if hit != null:
			return hit
	return null
