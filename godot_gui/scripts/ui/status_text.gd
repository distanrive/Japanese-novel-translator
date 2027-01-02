class_name StatusText
extends Label
## 共享状态文字组件：统一普通/成功/警告/错误四类语义，不在页面里切换主题变体。
## compact=true 使用说明字号（表单提示、页脚）；false 使用正文状态字号。

var compact := false
var tone := "idle"


func _init(is_compact: bool = false, initial_text: String = "",
		initial_tone: String = "idle") -> void:
	compact = is_compact
	text = initial_text
	set_tone(initial_tone)


func set_tone(value: String) -> void:
	match value:
		"ok", "success":
			tone = "ok"
		"warn", "warning":
			tone = "warn"
		"error", "danger":
			tone = "error"
		_:
			tone = "idle"
	if compact:
		match tone:
			"ok":
				theme_type_variation = "CaptionOk"
			"warn":
				theme_type_variation = "CaptionWarn"
			"error":
				theme_type_variation = "CaptionError"
			_:
				theme_type_variation = "Caption"
	else:
		match tone:
			"ok":
				theme_type_variation = "StatusOk"
			"warn":
				theme_type_variation = "StatusWarn"
			"error":
				theme_type_variation = "StatusError"
			_:
				theme_type_variation = "StatusIdle"


func set_status(value: String, next_tone: String = "idle") -> void:
	text = value
	set_tone(next_tone)
