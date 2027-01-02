class_name SettingRow
extends HBoxContainer
## 共享设置行：标签与控件保持在同一行。
##
## INLINE（配置页主体）：标签按文字自然宽度，紧跟原生输入框/选择框/数值框/按钮；
## 控件只取自身最小宽度，不拉伸。字段放入 FormGrid 后由 FormGrid 根据最小宽度
## 自动扩大栏跨度或换行，因此窄窗口下不会把标签踢到控件上方。
## FILTER（文件名过滤区）：保留原有的左侧固定标签列 + 右侧填充输入框。

enum Layout {
	INLINE,
	FILTER,
}

var label: Label
var control: Control
var row_layout: Layout = Layout.INLINE


func _init(label_text: String = "", control_node: Control = null,
		tip: String = "", mode: Layout = Layout.INLINE) -> void:
	row_layout = mode
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	alignment = BoxContainer.ALIGNMENT_BEGIN
	if mode == Layout.FILTER:
		add_theme_constant_override("separation", ThemePalette.FORM_FILTER_FIELD_GAP)
	else:
		add_theme_constant_override("separation", ThemePalette.FORM_FIELD_GAP)

	if not label_text.is_empty():
		label = Label.new()
		label.text = label_text
		label.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
		label.set_meta("config_label", label_text)
		if mode == Layout.FILTER:
			label.custom_minimum_size.x = ThemePalette.FORM_LABEL_W
		if not tip.is_empty():
			label.tooltip_text = tip
		add_child(label)

	if control_node == null:
		return
	control = control_node
	if not tip.is_empty() and not (control is CheckBox):
		control.tooltip_text = tip
	if not label_text.is_empty():
		control.set_meta("config_field", label_text)
	add_child(control)
