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


func _check_all(bars: Dictionary, expected: float, context: String) -> void:
	for phase in STAGES:
		_check(
				is_equal_approx(_bar_value(bars, phase), expected),
				"%s: %s bar is %.1f, expected %.1f" % [
						context, phase, _bar_value(bars, phase), expected])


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
	var first := "C:/fake/book-one"
	var second := "C:/fake/book-two"
	var third := "C:/fake/book-three"
	page.call("_on_folders_added", PackedStringArray([first, second, third]))

	# OCR phase: only the OCR bar moves.  The list's total percent must be the
	# backend `percent`, not `phase_percent`.
	page.call("_on_job_progress", first, 24.5, "OCR 识别 1 / 2 页", "ocr", 50.0)
	_check(is_equal_approx(_bar_value(bars, "ocr"), 50.0), "OCR bar did not use phase_percent")
	_check(is_equal_approx(_bar_value(bars, "translate"), 0.0), "translate should be empty during OCR")
	_check(is_equal_approx(_bar_value(bars, "merge"), 0.0), "merge should be empty during OCR")
	var files: Dictionary = page.get("_files")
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

	# The already-queued second job can fail before its first progress event.
	# All bars from job one must be reset, not left at 100%.
	page.call("_on_job_finished", second, false, false, "")
	_check_all(bars, 0.0, "after early failure")

	# Parse-only run: only OCR is entered; translate/merge must not be reported
	# as completed when the job succeeds.
	page.call("_on_job_progress", second, 100.0, "OCR 完成", "ocr", 100.0)
	page.call("_on_job_finished", second, true, false, "C:/fake/out-two")
	_check(is_equal_approx(_bar_value(bars, "ocr"), 100.0), "parse-only OCR should be complete")
	_check(is_equal_approx(_bar_value(bars, "translate"), 0.0), "parse-only marked translate complete")
	_check(is_equal_approx(_bar_value(bars, "merge"), 0.0), "parse-only marked merge complete")

	# A running job that is cancelled resets every stage bar.
	page.call("_on_job_progress", third, 60.0, "翻译 1 / 2 段", "translate", 50.0)
	page.call("_on_job_progress", third, 80.0, "段落合并 1 / 2 批", "merge", 25.0)
	_check(is_equal_approx(_bar_value(bars, "merge"), 25.0), "merge progress missing before cancel")
	page.call("_on_job_finished", third, false, true, "")
	_check_all(bars, 0.0, "after cancel")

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
