class_name PageFrame
extends Container
## 三个页面共用的页框：统一页边距、内容列、最小宽度与右侧滚动条槽位。
##
## 直接子节点都放在同一内容列；其中 ScrollContainer 会多占一个 PAGE_GUTTER 宽度，
## 滚动条出现或消失时标题、卡片、底栏的左/右缘不移动。滚动区内部与其余兄弟节点
## 因而共享完全相同的可见宽度。max_content_width = 0 表示使用全部可用宽度；
## 当前三页都用 0（同宽），最小内容宽 PAGE_MIN_W 保证在最小窗口 1024×640 仍可显示。

@export var max_content_width: float = ThemePalette.PAGE_MAX_W
@export var min_content_width: float = ThemePalette.PAGE_MIN_W
@export var content_separation: int = ThemePalette.PAGE_SECTION_GAP
@export var scrollbar_gutter: float = ThemePalette.PAGE_GUTTER


func _notification(what: int) -> void:
	if what == NOTIFICATION_SORT_CHILDREN:
		_layout_children()
	elif what == NOTIFICATION_READY:
		set_meta("page_frame", true)


func _get_minimum_size() -> Vector2:
	var margin := float(ThemePalette.PAGE_MARGIN)
	var children := _visible_children()
	var minimum := Vector2(
			margin * 2.0 + scrollbar_gutter + min_content_width,
			margin * 2.0)
	if children.size() > 1:
		minimum.y += float(content_separation * (children.size() - 1))
	for child in children:
		minimum.y += child.get_combined_minimum_size().y
	return minimum


func _visible_children() -> Array[Control]:
	var children: Array[Control] = []
	for child in get_children():
		if child is Control and (child as Control).visible:
			children.append(child as Control)
	return children


func _layout_children() -> void:
	var children := _visible_children()
	if children.is_empty():
		return

	var margin := float(ThemePalette.PAGE_MARGIN)
	var available_width := maxf(0.0, size.x - margin * 2.0)
	var gutter := clampf(scrollbar_gutter, 0.0, available_width)
	var content_width := maxf(0.0, available_width - gutter)
	if max_content_width > 0.0:
		content_width = minf(content_width, max_content_width)
	var group_width := content_width + gutter
	var x := margin + floorf((available_width - group_width) * 0.5)

	var separation := float(content_separation)
	var available_height := maxf(0.0, size.y - margin * 2.0)
	var required_height := separation * float(children.size() - 1)
	var expand_ratio_sum := 0.0
	for child in children:
		required_height += child.get_combined_minimum_size().y
		if (child.size_flags_vertical & Control.SIZE_EXPAND) != 0:
			expand_ratio_sum += maxf(child.size_flags_stretch_ratio, 0.0)
	var extra_height := maxf(0.0, available_height - required_height)

	var y := margin
	for child in children:
		var child_height := child.get_combined_minimum_size().y
		if (child.size_flags_vertical & Control.SIZE_EXPAND) != 0 and expand_ratio_sum > 0.0:
			child_height += extra_height * maxf(child.size_flags_stretch_ratio, 0.0) / expand_ratio_sum
		# 滚动区自身多占一个滚动条槽位；内部页面内容与其他兄弟节点仍共享同一列宽。
		var child_width := group_width if child is ScrollContainer else content_width
		fit_child_in_rect(child, Rect2(x, y, child_width, child_height))
		y += child_height + separation
