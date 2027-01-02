class_name ActionButton
extends Button
## 共享按钮组件：按语义角色选主题变体，按用途选统一最小尺寸。
## 业务页面不再手写 AccentButton/SuccessButton/... 或按钮宽高常量。

enum Role {
	SECONDARY,
	PRIMARY,
	TERTIARY,
	DANGER,
	SUCCESS,
	CELL,
	CELL_DANGER,
	CELL_SUCCESS,
}

enum SizePreset {
	CONTROL,
	TOOLBAR,
	FOOTER,
	INLINE,
}


var role: Role = Role.SECONDARY
var size_preset: SizePreset = SizePreset.CONTROL


func _init(button_text: String = "", button_role: Role = Role.SECONDARY,
		button_size: SizePreset = SizePreset.CONTROL) -> void:
	text = button_text
	role = button_role
	size_preset = button_size
	_apply_role()
	_apply_size()


static func variation_for(button_role: Role) -> String:
	match button_role:
		Role.PRIMARY:
			return "AccentButton"
		Role.TERTIARY:
			return "GhostButton"
		Role.DANGER:
			return "DangerButton"
		Role.SUCCESS:
			return "SuccessButton"
		Role.CELL:
			return "CellButton"
		Role.CELL_DANGER:
			return "CellDangerButton"
		Role.CELL_SUCCESS:
			return "CellSuccessButton"
		_:
			return "Button"


func _apply_role() -> void:
	theme_type_variation = variation_for(role)


func _apply_size() -> void:
	match size_preset:
		SizePreset.TOOLBAR:
			custom_minimum_size = Vector2(
					ThemePalette.WORK_ACTION_MIN_W, ThemePalette.WORK_ACTION_H)
		SizePreset.FOOTER:
			custom_minimum_size = Vector2(0.0, ThemePalette.ACTION_FOOTER_H)
		SizePreset.INLINE:
			custom_minimum_size = Vector2.ZERO
		_:
			# 宽度交给文字与主题内边距决定，不再撑满所在网格单元。
			custom_minimum_size = Vector2(0.0, ThemePalette.CONTROL_H)
