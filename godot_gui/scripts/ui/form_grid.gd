class_name FormGrid
extends Container
## 配置表单共用的 12 栏自适应网格。
##
## 每个 SettingRow 通过 meta "column_span" 指定希望的栏数（默认 12）。字段（标签与控件
## 同行）沿 12 等分栏位的左缘排列；当前栏宽不足以容纳字段最小宽度时，先自动扩大该字段
## 的栏跨度（例如 6/12 → 9/12），仍然放不下才换行。控件自身不被拉伸。

const COLUMNS := 12


func _init() -> void:
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	set_meta("form_grid", true)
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


func _watch_children() -> void:
	for child in get_children():
		if not (child is Control):
			continue
		var control := child as Control
		if not control.visibility_changed.is_connected(_on_child_layout_changed):
			control.visibility_changed.connect(_on_child_layout_changed)
		if not control.minimum_size_changed.is_connected(_on_child_layout_changed):
			control.minimum_size_changed.connect(_on_child_layout_changed)


func _on_child_layout_changed() -> void:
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


func _requested_span(child: Control) -> int:
	if not child.has_meta("column_span"):
		return COLUMNS
	return clampi(int(child.get_meta("column_span")), 1, COLUMNS)


func _column_width(total_width: float) -> float:
	var gap := ThemePalette.FORM_GRID_H_GAP
	return maxf(0.0, (total_width - gap * float(COLUMNS - 1)) / float(COLUMNS))


func _span_width(span: int, column_width: float) -> float:
	var gap := ThemePalette.FORM_GRID_H_GAP
	return float(span) * column_width + float(span - 1) * gap


func _effective_span(child: Control, column_width: float) -> int:
	var span := _requested_span(child)
	var minimum_width := child.get_combined_minimum_size().x
	while span < COLUMNS and _span_width(span, column_width) + 0.01 < minimum_width:
		span += 1
	return span


func _build_rows(children: Array[Control], total_width: float) -> Array:
	var column_width := _column_width(total_width)
	var flow := _flow_rows(children, column_width)
	return _balance_orphan_rows(children, column_width, flow)


func _flow_rows(children: Array[Control], column_width: float) -> Array:
	var rows: Array = []
	var row: Array = []
	var cursor := 0
	for child in children:
		var span := _effective_span(child, column_width)
		if cursor > 0 and cursor + span > COLUMNS:
			rows.append(row)
			row = []
			cursor = 0
		row.append({
			"control": child,
			"span": span,
			"column": cursor,
		})
		cursor += span
	if not row.is_empty():
		rows.append(row)
	return rows


## 流式排布若把偶数个字段排成 3+1 / 5+1 这种“末尾孤项”，在不改变字段顺序的
## 前提下尝试拆成更均衡的行（例如四项拆成 2+2）。只有每组都能放进 12 栏时才采用。
func _balance_orphan_rows(children: Array[Control], column_width: float,
		flow: Array) -> Array:
	if flow.size() < 2 or (flow[flow.size() - 1] as Array).size() != 1:
		return flow
	var count := children.size()
	if count < 4 or count % 2 != 0:
		return flow
	var group_size := int(count / 2.0)
	while group_size >= 2:
		if count % group_size == 0:
			var grouped := _grouped_rows(children, column_width, group_size)
			if not grouped.is_empty():
				return grouped
		group_size -= 1
	return flow


func _grouped_rows(children: Array[Control], column_width: float,
		group_size: int) -> Array:
	var rows: Array = []
	var index := 0
	while index < children.size():
		var row: Array = []
		var cursor := 0
		for _item in range(group_size):
			if index >= children.size():
				break
			var child := children[index]
			var span := _effective_span(child, column_width)
			if cursor + span > COLUMNS:
				return []
			row.append({
				"control": child,
				"span": span,
				"column": cursor,
			})
			cursor += span
			index += 1
		rows.append(row)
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
	height += ThemePalette.FORM_GRID_V_GAP * float(rows.size() - 1)
	return height


func _layout_width() -> float:
	if size.x > 0.0:
		return size.x
	return float(ThemePalette.PAGE_MIN_W)


func _get_minimum_size() -> Vector2:
	var children := _visible_children()
	if children.is_empty():
		return Vector2.ZERO
	return Vector2(0.0, _content_height(_build_rows(children, _layout_width())))


func _layout_children() -> void:
	var children := _visible_children()
	if children.is_empty():
		return
	var rows := _build_rows(children, size.x)
	var gap := ThemePalette.FORM_GRID_H_GAP
	var column_width := _column_width(size.x)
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
			var width := _span_width(span, column_width)
			fit_child_in_rect(child, Rect2(x, y, width, row_height))
		y += row_height + ThemePalette.FORM_GRID_V_GAP
