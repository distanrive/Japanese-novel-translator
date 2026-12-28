extends Container
## 配置页专用的居中纵向容器（不注册全局 class_name，由配置页 preload）。
##
## 页面把滚动区和固定底栏直接作为子节点加入本容器；本容器负责：
##   1. 把主内容列限制在 max_content_width 内并水平居中；
##   2. 始终把滚动条的槽位留在主内容列右侧，让标题、卡片、底栏同宽同起点；
##   3. 给纵向带 EXPAND 的子节点（滚动区）分配剩余高度，底栏按最小高度固定。
##
## 这样不依赖容易在窄窗口撑破布局的固定大宽度，也不需要运行时改主题边距。

@export var max_content_width := 1000.0
@export var content_separation := 10
@export var scrollbar_gutter := 12.0


func _notification(what: int) -> void:
	if what == NOTIFICATION_SORT_CHILDREN:
		_layout_children()


func _get_minimum_size() -> Vector2:
	var minimum := Vector2.ZERO
	var visible_count := 0
	for child in get_children():
		if not (child is Control) or not (child as Control).visible:
			continue
		var child_minimum := (child as Control).get_combined_minimum_size()
		minimum.x = maxf(minimum.x, child_minimum.x)
		minimum.y += child_minimum.y
		visible_count += 1
	if visible_count > 1:
		minimum.y += float(content_separation * (visible_count - 1))
	return minimum


func _layout_children() -> void:
	var children: Array[Control] = []
	for child in get_children():
		if child is Control and (child as Control).visible:
			children.append(child as Control)
	if children.is_empty():
		return

	var separation := float(content_separation)
	var content_height := separation * float(children.size() - 1)
	var expand_ratio_sum := 0.0
	for child in children:
		content_height += child.get_combined_minimum_size().y
		if (child.size_flags_vertical & Control.SIZE_EXPAND) != 0:
			expand_ratio_sum += maxf(child.size_flags_stretch_ratio, 0.0)

	var extra_height := maxf(0.0, size.y - content_height)
	var gutter := clampf(scrollbar_gutter, 0.0, size.x)
	var column_width := minf(max_content_width, maxf(0.0, size.x - gutter))
	var group_width := minf(size.x, column_width + gutter)
	var x := floorf((size.x - group_width) * 0.5)
	var y := 0.0

	for child in children:
		var child_height := child.get_combined_minimum_size().y
		if (child.size_flags_vertical & Control.SIZE_EXPAND) != 0 and expand_ratio_sum > 0.0:
			child_height += extra_height * maxf(child.size_flags_stretch_ratio, 0.0) / expand_ratio_sum
		# 滚动区自身多占一个滚动条槽位；它内部的卡片和固定底栏仍共享同一列宽。
		var child_width := group_width if child is ScrollContainer else column_width
		fit_child_in_rect(child, Rect2(x, y, child_width, child_height))
		y += child_height + separation
