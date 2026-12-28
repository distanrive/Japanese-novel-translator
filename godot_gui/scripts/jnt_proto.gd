class_name JntProto
extends RefCounted
## 日文轻小说翻译器 Godot 前端与 Python 后端之间的协议常量。
##
## 页面代码一律走这里的常量，改协议时只需要改这一处与 backend/main.py。

# ---------- 前端 -> 后端 ----------
const CMD_CONFIG_GET := "config_get"
const CMD_CONFIG_SET := "config_set"
const CMD_CONFIG_SET_API_KEY := "config_set_api_key"
const CMD_CONFIG_CLEAR_API_KEY := "config_clear_api_key"
const CMD_CONFIG_RESTORE := "config_restore"
const CMD_CONFIG_RECOVER := "config_recover"
const CMD_API_TEST_CONNECTION := "api_test_connection"
const CMD_API_LIST_MODELS := "api_list_models"
const CMD_MODEL_STATUS := "model_status"
const CMD_MODEL_PREPARE := "model_prepare"
const CMD_JOB_START := "job_start"
const CMD_JOB_STOP := "job_stop"
const CMD_JOB_STOP_ALL := "job_stop_all"
const CMD_ENV_PROBE := "env_probe"

# ---------- 后端 -> 前端 ----------
const MSG_HELLO_ACK := "hello_ack"
const MSG_ACK := "ack"
const MSG_ERROR := "error"
const MSG_CONFIG_DATA := "config_data"
const MSG_CONFIG_ERROR := "config_error"
const MSG_ENV_INFO := "env_info"
const MSG_JOB_STATUS := "job_status"
const MSG_JOB_PROGRESS := "job_progress"
const MSG_LOG := "log"
const MSG_JOB_FINISHED := "job_finished"
const MSG_CLIENTS := "clients"

# ---------- 行状态 ----------
# 后端按阶段发 job_status；idle 只存在于前端（刚加入、尚未开始）。
const STATUS_IDLE := "idle"
const STATUS_QUEUED := "queued"
const STATUS_PREPARE := "prepare"
const STATUS_OCR := "ocr"
const STATUS_RETRY := "retry"
const STATUS_CLEAN := "clean"
const STATUS_GLOSSARY := "glossary"
const STATUS_TRANSLATE := "translate"
const STATUS_EXPORT := "export"
const STATUS_DONE := "done"
const STATUS_ERROR := "error"
const STATUS_CANCELLED := "cancelled"
const STATUS_DISCONNECTED := "disconnected"

const STATUS_TEXT := {
	STATUS_IDLE: "未开始",
	STATUS_QUEUED: "排队中",
	STATUS_PREPARE: "准备中",
	STATUS_OCR: "OCR 识别",
	STATUS_RETRY: "重识别",
	STATUS_CLEAN: "整理文本",
	STATUS_GLOSSARY: "生成术语表",
	STATUS_TRANSLATE: "翻译中",
	STATUS_EXPORT: "导出中",
	STATUS_DONE: "完成",
	STATUS_ERROR: "失败",
	STATUS_CANCELLED: "已取消",
	STATUS_DISCONNECTED: "连接中断",
}

const ACTIVE_STATUSES := [
	STATUS_QUEUED,
	STATUS_PREPARE,
	STATUS_OCR,
	STATUS_RETRY,
	STATUS_CLEAN,
	STATUS_GLOSSARY,
	STATUS_TRANSLATE,
	STATUS_EXPORT,
]

const TERMINAL_STATUSES := [
	STATUS_DONE,
	STATUS_ERROR,
	STATUS_CANCELLED,
]


static func status_text(status: String) -> String:
	return str(STATUS_TEXT.get(status, status))


## 状态 -> 文字色（颜色本身仍来自 ThemePalette）。
static func status_color(status: String) -> Color:
	match status:
		STATUS_DONE:
			return ThemePalette.SUCCESS
		STATUS_PREPARE, STATUS_OCR, STATUS_RETRY, STATUS_CLEAN, STATUS_GLOSSARY, STATUS_TRANSLATE, STATUS_EXPORT:
			return ThemePalette.WARNING
		STATUS_ERROR:
			return ThemePalette.DANGER
		STATUS_DISCONNECTED:
			return ThemePalette.WARNING
		_:
			return ThemePalette.TEXT_SEC


static func is_active_status(status: String) -> bool:
	return status in ACTIVE_STATUSES


static func is_terminal_status(status: String) -> bool:
	return status in TERMINAL_STATUSES


## 日志级别 -> LogView 支持的等级名。
static func log_level_name(level: String) -> String:
	match level.to_upper():
		"ERROR", "CRITICAL":
			return "error"
		"WARNING", "WARN":
			return "warn"
		"DEBUG":
			return "debug"
		_:
			return "info"
