extends SceneTree
## Headless regression probe for:
##   * equal work/config/about PageFrame content widths at 1440p / 125% and minimum size;
##   * 12-column action button grid capacities 2 / 3 / 4 / 6 and left-edge alignment;
##   * OCR environment status on Config and read-only About page;
##   * fake environment / model messages (no real backend, config, OCR or API is used).
##
## Run from the repository root:
##   Godot_console.exe --headless --path godot_gui --script tests/godot_gui_pages_probe.gd -- \
##       --no-backend-autostart --reset-window --ui-scale=1.25

const WIDE := Vector2i(1600, 1200)       # 1280×960 logical at 125%
const MINIMUM := Vector2i(1280, 800)     # 1024×640 logical at 125%
const THREE_PER_ROW := Vector2i(1380, 800)  # 1104×640 logical at 125%
const SIX_PER_ROW := Vector2i(2000, 1200)   # 1600×960 logical at 125%
const EPS := 0.51

var failures: Array[String] = []
var checks := 0


func _init() -> void:
	call_deferred("_run")


func _run() -> void:
	_disable_net()
	root.size = WIDE
	var app = load("res://scenes/app.tscn").instantiate()
	root.add_child(app)
	await _settle(12)
	var pages: Dictionary = app.get("_pages")
	var config = pages.get("config")
	var work = pages.get("work")
	var about = pages.get("about")
	if config == null or work == null or about == null:
		_fail("pages were not created")
		_finish()
		return
	_check_window_restore_control(app)

	await _audit_equal_widths(app, pages, "wide")
	root.size = MINIMUM
	await _settle(10)
	await _audit_equal_widths(app, pages, "minimum")
	root.size = WIDE
	await _settle(10)

	# 12-column action grid: capacity still changes 2/3/4/6 with available width
	# while dense action-only groups keep content-sized widths on column edges.
	app.call("_show_page", "config")
	await _settle(4)
	await _audit_dense_button_grid([MINIMUM, THREE_PER_ROW, WIDE, SIX_PER_ROW])

	# OCR environment lives on Config; About is read-only.
	app.call("_show_page", "about")
	await _settle(6)
	_check(_visible_buttons(about).is_empty(), "About page must only show information, not buttons")
	_check(config.get("_ocr_env_status") is StatusText, "Config OCR status component is missing")
	_check(config.get("_prepare_ocr_button") is ActionButton, "Config prepare-OCR button is missing")
	_check(config.get("_refresh_ocr_button") is ActionButton, "Config refresh-OCR button is missing")
	_check(str((config.get("_prepare_ocr_button") as Button).text).contains("准备"),
			"Config prepare-OCR button text changed")

	await _audit_ocr_environment_messages(config)
	await _audit_about_env_readonly(about)
	await _audit_window_restore_action(app)
	_finish()


func _audit_equal_widths(app: Node, pages: Dictionary, label: String) -> void:
	var window := _logical_window()
	var expected := window.x - float(ThemePalette.NAV_W) \
			- float(ThemePalette.PAGE_MARGIN) * 2.0 - float(ThemePalette.PAGE_GUTTER)
	var page_frames: Array[PageFrame] = []
	for key in ["work", "config", "about"]:
		app.call("_show_page", key)
		await _settle(6)
		var page: PageFrame = pages.get(key) as PageFrame
		if page == null:
			_fail("%s/%s is not a PageFrame" % [label, key])
			continue
		_check(page.has_meta("page_frame"), "%s/%s missing page_frame metadata" % [label, key])
		page_frames.append(page)
		var content_control: Control = null
		if key == "work":
			content_control = _find_drop_zone(page)
		elif key == "config":
			content_control = _find_titled_group(page)
		else:
			content_control = _find_titled_group(page)
		if content_control == null:
			_fail("%s/%s content probe not found" % [label, key])
			continue
		var rect := content_control.get_global_rect()
		_check(absf(rect.position.x - (page.global_position.x + float(ThemePalette.PAGE_MARGIN))) <= EPS,
				"%s/%s content left edge is off the shared page margin: %.1f" % [
						label, key, rect.position.x])
		_check(absf(rect.size.x - expected) <= EPS,
				"%s/%s content width %.1f != expected %.1f" % [label, key, rect.size.x, expected])
		_check(rect.end.x <= window.x + EPS, "%s/%s content exceeds the window" % [label, key])
		if key == "config":
			var cards := _titled_groups(page)
			_check(cards.size() == 5, "%s/config expected 5 cards, got %d" % [label, cards.size()])
			for card in cards:
				_check(absf(card.get_global_rect().size.x - expected) <= EPS,
						"%s/config card width is not the shared column width" % label)
		if key == "about":
			for card in _titled_groups(page):
				_check(absf(card.get_global_rect().size.x - expected) <= EPS,
						"%s/about card width is not the shared column width" % label)
	if page_frames.size() == 3:
		var reference := page_frames[0].size
		for frame in page_frames:
			_check(frame.size.is_equal_approx(reference),
					"%s/page frames are not equal size: %s vs %s" % [label, str(frame.size), str(reference)])
	print("[gui-pages] %s content_width=%.1f logical_window=%.1f" % [label, expected, window.x])


func _audit_ocr_environment_messages(config: Node) -> void:
	config.set("_connected", true)
	var status: StatusText = config.get("_ocr_env_status")
	var detail: StatusText = config.get("_ocr_env_detail")
	var prepare_button: Button = config.get("_prepare_ocr_button")
	var refresh_button: Button = config.get("_refresh_ocr_button")
	if status == null or detail == null or prepare_button == null or refresh_button == null:
		_fail("OCR environment UI handles are incomplete")
		return

	config.set("_env_loading", true)
	config.set("_env_request_id", 11)
	config.call("_on_backend_message", {
		"type": "env_info",
		"id": 11,
		"ndlocr48_python": "C:/fake/ocr/python.exe",
		"ndlocr48_version": "fake-version",
		"model_cache": "C:/fake/models",
		"model_cache_exists": true,
		"model_status": {
			"ready": true,
			"venv_ready": true,
			"label": "NDLOCR-Lite",
			"official_models_dir": "C:/fake/models",
			"models": [{"id": "ocr48/demo.onnx", "state": "ready"}],
			"messages": [],
		},
	})
	_check(status.tone == "ok" and status.text.contains("就绪"), "ready environment was not shown as ready")
	_check(detail.text.contains("1/1") and detail.text.contains("fake-version"),
			"ready environment detail is incomplete")
	_check(not prepare_button.disabled and not refresh_button.disabled,
			"OCR buttons should enable after a successful probe")

	config.set("_env_loading", true)
	config.set("_env_request_id", 12)
	config.call("_on_backend_message", {
		"type": "env_info",
		"id": 12,
		"ndlocr48_python": "C:/fake/ocr/python.exe",
		"ndlocr48_version": "fake-version",
		"model_cache": "C:/fake/models",
		"model_cache_exists": false,
		"model_status": {
			"ready": false,
			"venv_ready": true,
			"label": "NDLOCR-Lite",
			"official_models_dir": "C:/fake/models",
			"models": [{"id": "ocr48/demo.onnx", "state": "missing"}],
			"messages": ["missing model"],
		},
	})
	_check(status.tone == "warn" and status.text.contains("尚未"), "incomplete environment was not shown as not ready")
	_check(detail.text.contains("0/1"), "missing model count is not shown")

	config.set("_model_loading", true)
	config.set("_model_request_id", 21)
	config.call("_on_backend_message", {
		"type": "ack",
		"id": 21,
		"cmd": JntProto.CMD_MODEL_PREPARE,
		"ok": false,
		"error": "fake preparation failure",
	})
	_check(status.tone == "error" and status.text.contains("fake preparation failure"),
			"model preparation failure is not shown")
	_check(not bool(config.get("_model_loading")), "model loading flag did not clear after failure")
	_check(not prepare_button.disabled, "prepare button stayed disabled after failure")

	config.call("_set_status", "sentinel", "idle")
	config.set("_env_loading", true)
	config.set("_env_request_id", 13)
	config.call("_on_backend_message", {
		"type": "error",
		"id": 13,
		"cmd": JntProto.CMD_ENV_PROBE,
		"message": "fake probe failure",
	})
	_check(status.tone == "error" and status.text.contains("fake probe failure"),
			"environment probe failure is not shown")
	_check((config.get("_status") as StatusText).text == "sentinel",
			"environment probe failure leaked into the config save status")
	_check(not bool(config.get("_env_loading")), "environment loading flag did not clear after failure")


func _audit_about_env_readonly(about: Node) -> void:
	var buttons := _visible_buttons(about)
	_check(buttons.is_empty(), "About page contains action buttons: %d" % buttons.size())
	_check(about.has_method("_on_backend_message"), "About page must still load read-only environment info")


func _check_buttons_on_grid(grid: ActionButtonGrid, capacity: int, expected_count: int,
		label: String) -> void:
	var controls: Array[Control] = []
	for child in grid.get_children():
		if child is Control and (child as Control).visible:
			controls.append(child as Control)
	_check(controls.size() == expected_count,
			"%s expected %d visible buttons, got %d" % [label, expected_count, controls.size()])
	if controls.is_empty():
		return
	controls.sort_custom(func(a: Control, b: Control) -> bool:
		return a.global_position.x + a.global_position.y * 10000.0 < b.global_position.x + b.global_position.y * 10000.0)
	var span := 12 / capacity
	var gap := float(ThemePalette.ACTION_GRID_GAP)
	var col_width := (grid.size.x - gap * 11.0) / 12.0
	var grid_rect := grid.get_global_rect()
	for index in range(controls.size()):
		var control := controls[index]
		var row := int(index / capacity)
		var column_in_row := index % capacity
		var start_column := column_in_row * span
		if grid.align_end and controls.size() <= capacity:
			start_column += 12 - controls.size() * span
		var expected_x := grid_rect.position.x + float(start_column) * (col_width + gap)
		var cell_width := float(span) * col_width + float(span - 1) * gap
		var expected_width := minf(cell_width, control.get_combined_minimum_size().x)
		_check(absf(control.global_position.x - expected_x) <= EPS,
				"%s button %d off its 12-column x edge: %.1f vs %.1f" % [
						label, index, control.global_position.x, expected_x])
		_check(absf(control.size.x - expected_width) <= EPS,
				"%s button %d is not content-sized: %.1f vs %.1f" % [
						label, index, control.size.x, expected_width])
		_check(control.size.x < cell_width - 1.0,
				"%s button %d is stretched across its whole grid cell" % [label, index])
		if index > 0:
			var previous_row := int((index - 1) / capacity)
			if row == previous_row:
				_check(absf(control.global_position.y - controls[index - 1].global_position.y) <= EPS,
						"%s buttons in one row are not vertically aligned" % label)
			else:
				_check(control.global_position.y > controls[index - 1].global_position.y,
						"%s button %d did not wrap to a new row" % [label, index])


func _audit_dense_button_grid(window_sizes: Array) -> void:
	var host := Control.new()
	host.mouse_filter = Control.MOUSE_FILTER_IGNORE
	host.size = Vector2(1600.0, 500.0)
	root.add_child(host)
	var grid := ActionButtonGrid.new()
	host.add_child(grid)
	for index in range(6):
		grid.add_child(ActionButton.new("选项%d" % (index + 1), ActionButton.Role.SECONDARY))
	grid.position = Vector2.ZERO
	var widths: Array[float] = [760.0, 840.0, 1016.0, 1336.0]
	for index in range(window_sizes.size()):
		root.size = window_sizes[index]
		await _settle(8)
		var width := widths[index]
		grid.size = Vector2(width, 360.0)
		await _settle(4)
		var expected_capacity := ActionButtonGrid.columns_for_width(width)
		_check(grid.get_columns_per_row() == expected_capacity,
				"dense grid expected capacity %d at width %.1f, got %d" % [
						expected_capacity, width, grid.get_columns_per_row()])
		_check_buttons_on_grid(grid, expected_capacity, 6, "dense_%d" % expected_capacity)
	host.queue_free()
	await _settle(4)


func _disable_net() -> void:
	var net := root.get_node_or_null("NetClient")
	if net != null:
		net.set("url", "ws://127.0.0.1:1")
		net.set("auto_reconnect", false)


func _logical_window() -> Vector2:
	return Vector2(root.size) / root.content_scale_factor


func _settle(frames: int = 6) -> void:
	for _i in range(frames):
		await process_frame


func _find_drop_zone(node: Node) -> FolderDropZone:
	if node is FolderDropZone:
		return node as FolderDropZone
	for child in node.get_children():
		var hit := _find_drop_zone(child)
		if hit != null:
			return hit
	return null


func _find_titled_group(node: Node) -> TitledGroup:
	if node is TitledGroup and (node as Control).is_visible_in_tree():
		return node as TitledGroup
	for child in node.get_children():
		var hit := _find_titled_group(child)
		if hit != null:
			return hit
	return null


func _titled_groups(node: Node) -> Array[TitledGroup]:
	var groups: Array[TitledGroup] = []
	if node is TitledGroup and (node as Control).is_visible_in_tree():
		groups.append(node as TitledGroup)
	for child in node.get_children():
		groups.append_array(_titled_groups(child))
	return groups


func _visible_buttons(node: Node) -> Array[Button]:
	var buttons: Array[Button] = []
	if node is Button and (node as Control).is_visible_in_tree():
		buttons.append(node as Button)
	for child in node.get_children():
		buttons.append_array(_visible_buttons(child))
	return buttons


func _check_window_restore_control(app: Node) -> void:
	var button: ActionButton = app.get("_restore_window_button")
	_check(button != null, "restore-window-size button is missing")
	if button != null:
		_check(button.text == "恢复窗口大小", "restore-window-size button text changed")
		_check(button.is_visible_in_tree(), "restore-window-size button is not visible")
		_check(not button.tooltip_text.is_empty(), "restore-window-size button lacks a tooltip")
	var scale_label := _find_meta(app, "ui_scale_label") as Label
	_check(scale_label != null, "UI scale label metadata is missing")
	if button != null and scale_label != null:
		_check(button.global_position.y < scale_label.global_position.y,
				"restore-window-size button must be above the UI scale control")
		_check(button.get_global_rect().end.y <= scale_label.global_position.y + EPS,
				"restore-window-size button overlaps the UI scale label")
	var shell := root.get_node_or_null("AppShell")
	_check(shell != null, "AppShell autoload is missing")
	if shell != null:
		_check(shell.call("get_default_window_size") == Vector2i(1600, 1200),
				"default window size should come from the project's 1600x1200 viewport")


func _audit_window_restore_action(app: Node) -> void:
	var button: ActionButton = app.get("_restore_window_button")
	if button == null:
		return
	root.size = Vector2i(1400, 900)
	await _settle(8)
	_check(root.size != Vector2i(1600, 1200),
			"probe setup failed: window was not resized away from default")
	button.pressed.emit()
	await _settle(8)
	_check(root.size == Vector2i(1600, 1200),
			"恢复窗口大小 did not return the window to 1600x1200: " + str(root.size))


func _find_meta(node: Node, key: String) -> Control:
	if node is Control and node.has_meta(key):
		return node as Control
	for child in node.get_children():
		var hit := _find_meta(child, key)
		if hit != null:
			return hit
	return null


func _check(condition: bool, message: String) -> void:
	checks += 1
	if not condition:
		_fail(message)


func _fail(message: String) -> void:
	failures.append(message)


func _finish() -> void:
	if failures.is_empty():
		print("[gui-pages] PASS checks=%d" % checks)
		quit(0)
	else:
		for failure in failures:
			printerr("[gui-pages] FAIL: " + failure)
		print("[gui-pages] FAILED failures=%d checks=%d" % [failures.size(), checks])
		quit(1)
