class_name FolderDropZone
extends Control
## 文件夹专用拖放区：拖入/选择一个**整本扫描图文件夹** -> 发出 `folders_added`。
##
## 本项目的输入单位是「直接包含扫描图的文件夹」，因此这里刻意不提供文件选择。
## 拖入单个文件、或多个没有图片的文件夹都会得到明确提示，而不会被悄悄加入队列。

signal folders_added(paths: PackedStringArray)

const IMAGE_EXTENSIONS := [
	".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff",
]

@export var hint_text := "把扫描图文件夹拖到这里" :
	set(v):
		hint_text = v
		if _hint != null:
			_hint.text = v

@export var button_text := "添加文件夹…" :
	set(v):
		button_text = v
		if _button != null:
			_button.text = v

@export var default_message := "每个文件夹应直接包含整本扫描图；可一次拖入多个文件夹"
@export var use_native_dialog := true

var _hint: Label
var _count: Label
var _button: Button
var _dialog: FileDialog

var _hovered := false
var _drag_over := false
var _last_drop_msec := -100000


func _init() -> void:
	var center := CenterContainer.new()
	center.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	center.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(center)

	var box := VBoxContainer.new()
	box.mouse_filter = Control.MOUSE_FILTER_IGNORE
	box.add_theme_constant_override("separation", 6)
	center.add_child(box)

	_hint = Label.new()
	_hint.text = hint_text
	_hint.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	_hint.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_hint.theme_type_variation = "DropHint"
	box.add_child(_hint)

	var row := CenterContainer.new()
	row.mouse_filter = Control.MOUSE_FILTER_IGNORE
	box.add_child(row)
	_button = Button.new()
	_button.text = button_text
	_button.theme_type_variation = "AccentButton"
	_button.tooltip_text = "选择第一层直接包含扫描图的文件夹"
	_button.pressed.connect(_pick_folder)
	row.add_child(_button)

	_count = Label.new()
	_count.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	_count.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_count.theme_type_variation = "Caption"
	box.add_child(_count)


func _ready() -> void:
	mouse_filter = Control.MOUSE_FILTER_STOP
	custom_minimum_size.y = maxf(custom_minimum_size.y, ThemePalette.DROPBOX_MIN_H)
	resized.connect(queue_redraw)
	mouse_entered.connect(func(): _set_hovered(true))
	mouse_exited.connect(func(): _set_hovered(false))
	tooltip_text = "仅支持文件夹，不读取单个图片文件"
	_refresh(default_message, false)

	# 某些平台/嵌入窗口只会发 Window.files_dropped（不带落点）；鼠标在本框内时接住。
	var win := get_window()
	if win != null and not win.files_dropped.is_connected(_on_window_files_dropped):
		win.files_dropped.connect(_on_window_files_dropped)


# ---------------------------------------------------------------- 对外接口

## 校验并加入文件夹，返回真正发出的文件夹数量。
func add_folders(paths: PackedStringArray) -> int:
	var seen := {}
	var found := PackedStringArray()
	var skipped_without_images := 0
	var skipped_files := 0
	for raw in paths:
		var path := raw.strip_edges().simplify_path()
		if path.is_empty():
			continue
		if not DirAccess.dir_exists_absolute(path):
			# 本控件只接受文件夹；拖入图片等单个文件时明确拒绝。
			if FileAccess.file_exists(path):
				skipped_files += 1
			continue
		if not _folder_has_images(path):
			skipped_without_images += 1
			continue
		if not seen.has(path):
			seen[path] = true
			found.append(path)
	found.sort()

	if found.is_empty():
		if skipped_files > 0:
			_refresh("只支持文件夹，不支持单个图片文件", true)
		elif skipped_without_images > 0:
			_refresh("所选文件夹第一层没有可识别的图片", true)
		else:
			_refresh("没有找到可用的扫描图文件夹", true)
		return 0

	var message := "已选择 %d 个文件夹" % found.size()
	var skipped := skipped_without_images + skipped_files
	if skipped > 0:
		message += "（跳过 %d 个不符合要求的项目）" % skipped
	_refresh(message, false)
	folders_added.emit(found)
	return found.size()


func _folder_has_images(folder: String) -> bool:
	var dir := DirAccess.open(folder)
	if dir == null:
		return false
	dir.list_dir_begin()
	var name := dir.get_next()
	while name != "":
		if not dir.current_is_dir() and not name.begins_with("."):
			if ("." + name.get_extension().to_lower()) in IMAGE_EXTENSIONS:
				dir.list_dir_end()
				return true
		name = dir.get_next()
	dir.list_dir_end()
	return false


# ---------------------------------------------------------------- 选择文件夹

func _pick_folder() -> void:
	if _dialog == null:
		_dialog = FileDialog.new()
		_dialog.access = FileDialog.ACCESS_FILESYSTEM
		_dialog.file_mode = FileDialog.FILE_MODE_OPEN_DIR
		_dialog.title = "选择扫描图文件夹"
		_dialog.use_native_dialog = use_native_dialog
		_dialog.dir_selected.connect(func(p: String): add_folders(PackedStringArray([p])))
		_dialog.file_selected.connect(func(p: String): add_folders(PackedStringArray([p])))
		add_child(_dialog)
	_dialog.popup_centered_ratio(0.55)


# ---------------------------------------------------------------- 拖放

func _notification(what: int) -> void:
	if what == NOTIFICATION_DRAG_END:
		_set_drag_over(false)


func _can_drop_data(at_position: Vector2, data: Variant) -> bool:
	var ok := not extract_files(data).is_empty()
	_set_drag_over(ok and Rect2(Vector2.ZERO, size).has_point(at_position))
	return ok


func _drop_data(_at_position: Vector2, data: Variant) -> void:
	_set_drag_over(false)
	var files := extract_files(data)
	if files.is_empty():
		return
	_last_drop_msec = Time.get_ticks_msec()
	add_folders(files)


func _on_window_files_dropped(files: PackedStringArray) -> void:
	if Time.get_ticks_msec() - _last_drop_msec < 300:
		return
	if not get_global_rect().has_point(get_global_mouse_position()):
		return
	_last_drop_msec = Time.get_ticks_msec()
	add_folders(files)


static func extract_files(data: Variant) -> PackedStringArray:
	var out := PackedStringArray()
	if data is PackedStringArray:
		out = data
	elif data is Array:
		for f in data:
			out.append(str(f))
	elif data is String:
		out.append(data)
	elif data is Dictionary:
		var files: Variant = data.get("files", null)
		if files is PackedStringArray:
			out = files
		elif files is Array:
			for f in files:
				out.append(str(f))
	return out


# ---------------------------------------------------------------- 内部/绘制

func _set_hovered(v: bool) -> void:
	if _hovered == v:
		return
	_hovered = v
	queue_redraw()


func _set_drag_over(v: bool) -> void:
	if _drag_over == v:
		return
	_drag_over = v
	queue_redraw()


func _refresh(message: String, is_error: bool) -> void:
	if _count == null:
		return
	_count.text = message
	_count.theme_type_variation = "CaptionError" if is_error else "Caption"


func _theme_color(name: StringName, fallback: Color) -> Color:
	var t := &"FolderDropZone"
	return get_theme_color(name, t) if has_theme_color(name, t) else fallback


func _draw() -> void:
	var bg := _theme_color(&"bg_color", ThemePalette.SURFACE)
	var border := _theme_color(&"border_color", ThemePalette.BORDER_STRONG)
	if _drag_over:
		bg = _theme_color(&"bg_drop_color", ThemePalette.ACCENT_SOFT_HOVER)
		border = _theme_color(&"border_drop_color", ThemePalette.ACCENT)
	elif _hovered:
		bg = _theme_color(&"bg_hover_color", ThemePalette.SURFACE_ALT)
		border = _theme_color(&"border_hover_color", ThemePalette.ACCENT)

	var rect := Rect2(
			Vector2.ONE * ThemePalette.DROPBOX_BORDER_W * 0.5,
			size - Vector2.ONE * ThemePalette.DROPBOX_BORDER_W)
	var radius := float(ThemePalette.RADIUS_LG)

	var sb := StyleBoxFlat.new()
	sb.bg_color = bg
	sb.set_corner_radius_all(radius)
	draw_style_box(sb, rect)

	var pts := round_rect_perimeter(rect, radius)
	var on := true
	var left := ThemePalette.DROPBOX_DASH
	for i in range(pts.size() - 1):
		var a := pts[i]
		var b := pts[i + 1]
		var seg := a.distance_to(b)
		if seg <= 0.0001:
			continue
		var t := 0.0
		while t < seg:
			var step := minf(left, seg - t)
			if on and step > 0.0001:
				draw_line(
						a.lerp(b, t / seg), a.lerp(b, (t + step) / seg),
						border, ThemePalette.DROPBOX_BORDER_W, true)
			t += step
			left -= step
			if left <= 0.0001:
				on = not on
				left = ThemePalette.DROPBOX_DASH if on else ThemePalette.DROPBOX_GAP


static func round_rect_perimeter(
		rect: Rect2, radius: float, arc_steps := 5) -> PackedVector2Array:
	var r := clampf(radius, 0.0, minf(rect.size.x, rect.size.y) * 0.5)
	var p := rect.position
	var e := rect.end
	var pts := PackedVector2Array()
	if r <= 0.5:
		pts.append(p)
		pts.append(Vector2(e.x, p.y))
		pts.append(e)
		pts.append(Vector2(p.x, e.y))
		pts.append(p)
		return pts

	pts.append(Vector2(p.x + r, p.y))
	pts.append(Vector2(e.x - r, p.y))
	_append_arc(pts, Vector2(e.x - r, p.y + r), r, -PI * 0.5, 0.0, arc_steps)
	pts.append(Vector2(e.x, e.y - r))
	_append_arc(pts, Vector2(e.x - r, e.y - r), r, 0.0, PI * 0.5, arc_steps)
	pts.append(Vector2(p.x + r, e.y))
	_append_arc(pts, Vector2(p.x + r, e.y - r), r, PI * 0.5, PI, arc_steps)
	pts.append(Vector2(p.x, p.y + r))
	_append_arc(pts, Vector2(p.x + r, p.y + r), r, PI, PI * 1.5, arc_steps)
	pts.append(pts[0])
	return pts


static func _append_arc(
		pts: PackedVector2Array, center: Vector2, radius: float,
		from: float, to: float, steps: int) -> void:
	for i in range(steps + 1):
		var a := lerpf(from, to, float(i) / float(steps))
		pts.append(center + Vector2(cos(a), sin(a)) * radius)
