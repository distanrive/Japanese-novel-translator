extends SceneTree
## Headless state regression probe for the work-page per-stage progress bars.
##
## Run from the repository root:
##   Godot_console.exe --headless --path godot_gui --script tests/godot_work_progress_probe.gd -- \
##       --no-backend-autostart
##
## No backend, network, real config or real task is used: job events are
## delivered directly to the page's handlers.  Only the three stages with
## useful progress granularity have bars: OCR / translation / paragraph merge.
## The list column's total percent is checked to pass through unchanged; only
## the stage bars use phase_percent.
##
## Stage progress is stored per folder.  Selecting a row pins the three bars to
## that folder; updates for other folders keep accumulating without moving the
## bars.  With no selection the bars follow the most recent stage update.

const STAGES := ["ocr", "translate", "merge"]
var failures: Array[String] = []


func _init() -> void:
	call_deferred("_run")


func _check(condition: bool, message: String) -> void:
	if not condition:
		failures.append(message)


func _bar_value(bars: Dictionary, phase: String) -> float:
	var bar: ProgressBar = bars.get(phase)
	return bar.value if bar != null else -1.0


func _bar_tooltip(bars: Dictionary, phase: String) -> String:
	var bar: ProgressBar = bars.get(phase)
	return bar.tooltip_text if bar != null else ""


func _check_all(bars: Dictionary, expected: float, context: String) -> void:
	for phase in STAGES:
		_check(
				is_equal_approx(_bar_value(bars, phase), expected),
				"%s: %s bar is %.1f, expected %.1f" % [
						context, phase, _bar_value(bars, phase), expected])


func _check_values(
		bars: Dictionary, ocr: float, translate: float, merge: float,
		context: String) -> void:
	_check(
			is_equal_approx(_bar_value(bars, "ocr"), ocr),
			"%s: OCR bar is %.1f, expected %.1f" % [
					context, _bar_value(bars, "ocr"), ocr])
	_check(
			is_equal_approx(_bar_value(bars, "translate"), translate),
			"%s: translate bar is %.1f, expected %.1f" % [
					context, _bar_value(bars, "translate"), translate])
	_check(
			is_equal_approx(_bar_value(bars, "merge"), merge),
			"%s: merge bar is %.1f, expected %.1f" % [
					context, _bar_value(bars, "merge"), merge])


func _run() -> void:
	var net := root.get_node_or_null("NetClient")
	if net != null:
		net.set("url", "ws://127.0.0.1:1")
		net.set("auto_reconnect", false)
	var app = load("res://scenes/app.tscn").instantiate()
	root.add_child(app)
	app.call("_show_page", "work")
	await process_frame
	await process_frame
	var pages: Dictionary = app.get("_pages")
	var page = pages.get("work")
	if page == null:
		_fail("WorkPage was not created")
		return
	var bars: Dictionary = page.get("_stage_bars")
	if bars.size() != STAGES.size():
		_fail("expected %d stage bars, got %d" % [STAGES.size(), bars.size()])
		return
	if bars.has("glossary"):
		_fail("glossary must not have a progress bar")
	for phase in STAGES:
		if not bars.has(phase):
			_fail("missing stage bar: %s" % phase)
			return
	_check_all(bars, 0.0, "initial")
	_check(
			str(page.get("_progress_path")).is_empty(),
			"initial displayed stage path should be empty")
	var first := "C:/fake/book-one"
	var second := "C:/fake/book-two"
	var third := "C:/fake/book-three"
	var fourth := "C:/fake/book-four"
	page.call("_on_folders_added", PackedStringArray([first, second, third, fourth]))
	var files: Dictionary = page.get("_files")
	var table: TreeTable = page.get("_table")
	var first_item: TreeTableItem = files[first]["item"]
	var second_item: TreeTableItem = files[second]["item"]
	var third_item: TreeTableItem = files[third]["item"]
	var fourth_item: TreeTableItem = files[fourth]["item"]

	# ---- No selection: follow the most recent stage update (legacy behavior).
	page.call("_on_job_progress", first, 24.5, "OCR 识别 1 / 2 页", "ocr", 50.0)
	_check(is_equal_approx(_bar_value(bars, "ocr"), 50.0), "OCR bar did not use phase_percent")
	_check(is_equal_approx(_bar_value(bars, "translate"), 0.0), "translate should be empty during OCR")
	_check(is_equal_approx(_bar_value(bars, "merge"), 0.0), "merge should be empty during OCR")
	var info: Dictionary = files.get(first, {})
	_check(
			is_equal_approx(float(info.get("percent", -1.0)), 24.5),
			"list total percent was changed by phase_percent")
	_check(
			str(page.get("_progress_path")) == first,
			"active stage job path not recorded")

	# Glossary progress has no bar and must not move the three stage bars.
	page.call("_on_job_progress", first, 40.0, "术语表检索 1 / 2", "glossary", 50.0)
	_check(is_equal_approx(_bar_value(bars, "ocr"), 50.0), "glossary progress touched OCR bar")
	_check(is_equal_approx(_bar_value(bars, "translate"), 0.0), "glossary progress started translate bar")

	# Translation phase: OCR completes, translate moves, merge stays empty.
	page.call("_on_job_progress", first, 70.0, "翻译 1 / 2 段", "translate", 25.0)
	_check(is_equal_approx(_bar_value(bars, "ocr"), 100.0), "OCR not complete during translate")
	_check(is_equal_approx(_bar_value(bars, "translate"), 25.0), "translate bar wrong")
	_check(is_equal_approx(_bar_value(bars, "merge"), 0.0), "merge should not start yet")
	page.call("_on_job_progress", first, 90.0, "翻译 2 / 2 段", "translate", 100.0)
	_check(is_equal_approx(_bar_value(bars, "translate"), 100.0), "translate bar did not finish")

	# Merge phase: OCR/translate stay complete, merge moves.  The list total
	# remains the backend total (94% in real runs after translation).
	page.call("_on_job_progress", first, 94.0, "段落合并 1 / 2 批", "merge", 50.0)
	_check(is_equal_approx(_bar_value(bars, "ocr"), 100.0), "merge touched OCR bar")
	_check(is_equal_approx(_bar_value(bars, "translate"), 100.0), "merge touched translate bar")
	_check(is_equal_approx(_bar_value(bars, "merge"), 50.0), "merge bar did not move")
	info = files.get(first, {})
	_check(
			is_equal_approx(float(info.get("percent", -1.0)), 94.0),
			"list total percent changed during merge")
	page.call("_on_job_progress", first, 95.0, "段落合并 2 / 2 批", "merge", 100.0)
	_check(is_equal_approx(_bar_value(bars, "merge"), 100.0), "merge bar did not finish")

	# Export has no bar and must not touch the three bars; completion keeps the
	# entered stages at 100%.
	page.call("_on_job_progress", first, 97.0, "导出 Markdown 和插图", "export", 50.0)
	_check_all(bars, 100.0, "after export progress")
	page.call("_on_job_finished", first, true, false, "C:/fake/out-one")
	_check_all(bars, 100.0, "after success")
	_check(str(page.get("_progress_path")) == first, "unselected fallback did not keep last book")

	# ---- Selecting a row pins the bars to that folder.
	table.select(second_item)
	_check(str(page.get("_selected_path")) == second, "second row was not selected")
	_check_all(bars, 0.0, "untouched second selection")
	_check(str(page.get("_progress_path")) == second, "selected path not displayed")

	# A selected queued job that fails before its first progress event must not
	# leave the previously selected 100% bars visible.
	page.call("_on_job_finished", second, false, false, "")
	_check_all(bars, 0.0, "after selected early failure")

	# Clearing the selection returns to the unselected follow behavior.
	table.select(null)
	_check(str(page.get("_selected_path")).is_empty(), "selection was not cleared")
	_check(str(page.get("_progress_path")) == first, "deselect did not return to fallback")
	_check_all(bars, 100.0, "unselected fallback after early failure")

	# Parse-only run: only OCR is entered; translate/merge must not be reported
	# as completed when the job succeeds.
	table.select(second_item)
	page.call("_on_job_progress", second, 100.0, "OCR 完成", "ocr", 100.0)
	page.call("_on_job_finished", second, true, false, "C:/fake/out-two")
	_check_values(bars, 100.0, 0.0, 0.0, "selected parse-only completion")
	_check(
			_bar_tooltip(bars, "translate") == "翻译：未运行",
			"parse-only translate should be marked not run")

	# Switching rows shows each folder's own stored state.
	table.select(first_item)
	_check_all(bars, 100.0, "select completed first")
	table.select(second_item)
	_check_values(bars, 100.0, 0.0, 0.0, "select parse-only second")
	table.select(third_item)
	_check_all(bars, 0.0, "select untouched third")

	# Background jobs keep accumulating progress while third is selected, but
	# the visible bars stay pinned to third.  Updates for third itself show up.
	page.call("_on_job_progress", fourth, 15.0, "OCR 识别 1 / 2 页", "ocr", 35.0)
	_check_all(bars, 0.0, "background fourth OCR moved selected third")
	page.call("_on_job_progress", third, 20.0, "OCR 识别 1 / 2 页", "ocr", 40.0)
	_check_values(bars, 40.0, 0.0, 0.0, "selected third OCR update")
	page.call("_on_job_progress", fourth, 65.0, "翻译 1 / 2 段", "translate", 20.0)
	_check_values(bars, 40.0, 0.0, 0.0, "background fourth translate moved selected third")
	page.call("_on_job_progress", second, 88.0, "翻译 2 / 2 段", "translate", 80.0)
	_check_values(bars, 40.0, 0.0, 0.0, "background second translate moved selected third")
	_check(str(page.get("_selected_path")) == third, "selection changed by background update")

	# Each row now has a distinct accumulated state.
	table.select(fourth_item)
	_check_values(bars, 100.0, 20.0, 0.0, "select background-updated fourth")
	table.select(second_item)
	_check_values(bars, 100.0, 80.0, 0.0, "select background-updated second")
	table.select(first_item)
	_check_all(bars, 100.0, "select completed first again")
	table.select(third_item)
	_check_values(bars, 40.0, 0.0, 0.0, "select third after background updates")

	# Selected job finishing keeps only the stages it actually entered at 100%.
	page.call("_on_job_progress", third, 70.0, "翻译 1 / 2 段", "translate", 50.0)
	_check_values(bars, 100.0, 50.0, 0.0, "selected third translate update")
	page.call("_on_job_finished", third, true, false, "C:/fake/out-three")
	_check_values(bars, 100.0, 100.0, 0.0, "selected third success")
	_check(
			_bar_tooltip(bars, "merge") == "合并：未运行",
			"third merge should be marked not run")

	# Cancelling the selected job resets its stored bars; another job's stored
	# state must remain intact.
	table.select(fourth_item)
	page.call("_on_job_progress", fourth, 80.0, "段落合并 1 / 2 批", "merge", 25.0)
	_check_values(bars, 100.0, 100.0, 25.0, "selected fourth merge update")
	page.call("_on_job_finished", fourth, false, true, "")
	_check_all(bars, 0.0, "selected fourth cancellation")
	table.select(third_item)
	_check_values(bars, 100.0, 100.0, 0.0, "third state survived fourth cancellation")

	# Starting a completed folder again resets that folder's selected bars.
	table.select(first_item)
	_check_all(bars, 100.0, "first before rerun")
	page.call("_on_job_status", first, "queued")
	_check_all(bars, 0.0, "selected first queued for rerun")
	_check(
			_bar_tooltip(bars, "ocr") == "OCR：未开始",
			"rerun queued tooltip should be reset")
	page.call("_on_job_progress", first, 6.0, "OCR 识别 1 / 2 页", "ocr", 10.0)
	_check_values(bars, 10.0, 0.0, 0.0, "first rerun OCR")

	# Removing the selected row clears the selection and falls back to the
	# latest displayed source instead of keeping the removed job's bars.
	table.select(second_item)
	_check_values(bars, 100.0, 80.0, 0.0, "second before removal")
	page.call("_remove_file", second)
	_check(str(page.get("_selected_path")).is_empty(), "removed selected row still selected")
	_check(str(page.get("_progress_path")) == first, "removal fallback should be first")
	_check_values(bars, 10.0, 0.0, 0.0, "after removing selected second")
	_check(not files.has(second), "removed row still in file map")

	if failures.is_empty():
		print("[work-progress] PASS")
		quit(0)
	else:
		for failure in failures:
			printerr("[work-progress] FAIL: " + failure)
		quit(1)


func _fail(message: String) -> void:
	printerr("[work-progress] FAIL: " + message)
	quit(1)
