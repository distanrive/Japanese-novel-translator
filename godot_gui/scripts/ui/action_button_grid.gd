class_name ActionButtonGrid
extends Container
## 配置页操作按钮的 12 栏自适应网格。
##
## 按可用宽度从 2 / 3 / 4 / 6 个/行中选一档，再把 12 栏等分给按钮槽位：
## 6 个/行 → 每槽 2 栏；4 个/行 → 3 栏；3 个/行 → 4 栏；2 个/行 → 6 栏。
## 每个按钮的左缘对齐槽位的 12 栏左边界，宽度取按钮自身最小宽度（文字 + 内边距），
## 不再被拉伸到整栏。控件最小宽度超过槽位宽时才收到槽位宽度内。
## 按钮可用 meta "column_span" 指定 1–12 栏（例如更宽的按钮），默认使用当前档位。
## align_end 只在全部按钮能放进同一行时把整组靠右对齐；换行后仍从第一栏开始。
## 带 meta "grid_leading" 的子控件（底栏状态文字）优先占左侧剩余栏位；放不下时
## 独占一行，按钮在下一行继续按同一套 12 栏排列。

@export var align_end := false


func _init() -> void:
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	set_meta("action_grid", true)
	resized.connect(_on_grid_resized)


func _notification(what: int) -> void:
	if what == NOTIFICATION_SORT_CHILDREN:
		_layout_children()
	elif what == NOTIFICATION_RESIZED:
		update_minimum_size()
		queue_sort()
	elif what == NOTIFICATION_CHILD_ORDER_CHANGED:
		_watch_children()
		update_minimum_size()
		queue_sort()


static func columns_for_width(width: float) -> int:
	if width >= ThemePalette.ACTION_GRID_SIX_MIN_W:
		return 6
	if width >= ThemePalette.ACTION_GRID_FOUR_MIN_W:
		return 4
	if width >= ThemePalette.ACTION_GRID_THREE_MIN_W:
		return 3
	return 2


static func span_for_columns(columns: int) -> int:
	match columns:
		6:
			return 2
		4:
			return 3
		3:
			return 4
		2:
			return 6
		_:
			return 3


func get_columns_per_row() -> int:
	return columns_for_width(size.x)


func get_column_span() -> int:
	return span_for_columns(get_columns_per_row())


func _watch_children() -> void:
	for child in get_children():
		if child is Control and not child.visibility_changed.is_connected(_on_child_visibility_changed):
			child.visibility_changed.connect(_on_child_visibility_changed)


func _on_child_visibility_changed() -> void:
	update_minimum_size()
	queue_sort()


func _on_grid_resized() -> void:
	update_minimum_size()
	queue_sort()


func _visible_children() -> Array[Control]:
	var children: Array[Control] = []
	for child in get_children():
		if child is Control and (child as Control).visible:
			children.append(child as Control)
	return children


func _default_span() -> int:
	return span_for_columns(columns_for_width(size.x))


func _span_for(child: Control, default_span: int) -> int:
	if not child.has_meta("column_span"):
		return default_span
	return clampi(int(child.get_meta("column_span")), 1, 12)


func _rows_for_children(children: Array[Control], base_span: int) -> Array:
	var spans: Array[int] = []
	var total := 0
	for child in children:
		var span := _span_for(child, base_span)
		spans.append(span)
		total += span
	var start_column := 0
	if align_end and total <= 12:
		start_column = 12 - total

	var rows: Array = []
	var row: Array = []
	var cursor := start_column
	for index in range(children.size()):
		var span := spans[index]
		if cursor + span > 12:
			rows.append(row)
			row = []
			cursor = 0
		row.append({
			"control": children[index],
			"span": span,
			"column": cursor,
		})
		cursor += span
	if not row.is_empty():
		rows.append(row)
	return rows


func _leading_child(children: Array[Control]) -> Control:
	for child in children:
		if child.has_meta("grid_leading"):
			return child
	return null


func _rows_with_leading(children: Array[Control], base_span: int,
		leading: Control) -> Array:
	var actions: Array[Control] = []
	for child in children:
		if child != leading:
			actions.append(child)
	var spans: Array[int] = []
	var total := 0
	for child in actions:
		var span := _span_for(child, base_span)
		spans.append(span)
		total += span
	var rows: Array = []
	if total <= 8:
		var leading_span := 12 - total
		var row: Array = [{
			"control": leading,
			"span": leading_span,
			"column": 0,
		}]
		var column := leading_span
		for index in range(actions.size()):
			row.append({
				"control": actions[index],
				"span": spans[index],
				"column": column,
			})
			column += spans[index]
		rows.append(row)
		return rows
	rows.append([{
		"control": leading,
		"span": 12,
		"column": 0,
	}])
	var action_row: Array = []
	var cursor := 0
	for index in range(actions.size()):
		if cursor + spans[index] > 12:
			rows.append(action_row)
			action_row = []
			cursor = 0
		action_row.append({
			"control": actions[index],
			"span": spans[index],
			"column": cursor,
		})
		cursor += spans[index]
	if not action_row.is_empty():
		rows.append(action_row)
	return rows


func _content_height(rows: Array) -> float:
	if rows.is_empty():
		return 0.0
	var height := 0.0
	for row in rows:
		var row_height := 0.0
		for item in row:
			var child: Control = item["control"]
			row_height = maxf(row_height, child.get_combined_minimum_size().y)
		height += row_height
	if rows.size() > 1:
		height += ThemePalette.ACTION_GRID_V_GAP * float(rows.size() - 1)
	return height


func _get_minimum_size() -> Vector2:
	var children := _visible_children()
	if children.is_empty():
		return Vector2.ZERO
	var width := size.x
	if width <= 0.0:
		width = ThemePalette.ACTION_GRID_SIX_MIN_W
	var base_span := span_for_columns(columns_for_width(width))
	var leading := _leading_child(children)
	var rows: Array
	if leading != null:
		rows = _rows_with_leading(children, base_span, leading)
	else:
		rows = _rows_for_children(children, base_span)
	return Vector2(0.0, _content_height(rows))


func _layout_children() -> void:
	var children := _visible_children()
	if children.is_empty():
		return
	var gap := ThemePalette.ACTION_GRID_GAP
	var column_width := maxf(0.0, (size.x - gap * 11.0) / 12.0)
	var leading := _leading_child(children)
	var rows: Array
	if leading != null:
		rows = _rows_with_leading(children, _default_span(), leading)
	else:
		rows = _rows_for_children(children, _default_span())
	var y := 0.0
	for row in rows:
		var row_height := 0.0
		for item in row:
			var child: Control = item["control"]
			row_height = maxf(row_height, child.get_combined_minimum_size().y)
		for item in row:
			var child: Control = item["control"]
			var column := int(item["column"])
			var span := int(item["span"])
			var x := float(column) * (column_width + gap)
			var cell_width := float(span) * column_width + float(span - 1) * gap
			var width := cell_width
			if not child.has_meta("grid_leading"):
				width = minf(cell_width, child.get_combined_minimum_size().x)
			fit_child_in_rect(child, Rect2(x, y, width, row_height))
		y += row_height + ThemePalette.ACTION_GRID_V_GAP
