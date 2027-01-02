class_name ThemePalette
extends RefCounted
## 设计令牌（Design Tokens）——全项目样式唯一可调来源。
##
## 所有颜色、圆角、字号、间距都在这里集中定义；`ThemeFactory` 据此构建全局主题，
## 共享控件（PageFrame / SettingRow / ActionButton / StatusText）也从此读取默认值。
## 调样式时先改这里，不要在页面脚本里写颜色、字号或尺寸常量。

# ---------- 中性色 ----------
const SURFACE := Color(1.0, 1.0, 1.0)             # 卡片/输入底色     #ffffff
const SURFACE_ALT := Color(0.929, 0.937, 0.949)   # 悬停底色          #edf0f2
const BORDER := Color(0.847, 0.867, 0.898)        # 常规边框          #d8dde5
const BORDER_STRONG := Color(0.761, 0.788, 0.827) # 强边框/按下       #c2c9d3
const TRANSPARENT := Color(0.0, 0.0, 0.0, 0.0)

# ---------- 文字 ----------
const TEXT := Color(0.122, 0.153, 0.200)          # 主文字            #1f2733
const TEXT_SEC := Color(0.333, 0.376, 0.431)      # 次要文字          #55606e
const TEXT_DIS := Color(0.596, 0.631, 0.675)      # 禁用文字          #98a1ac
const TEXT_ON_ACCENT := Color(1.0, 1.0, 1.0)      # 强调底上的文字     #ffffff

# ---------- 强调 / 主色 ----------
const ACCENT := Color(0.290, 0.565, 0.850)        # 主色              #4a90d9
const ACCENT_HOVER := Color(0.243, 0.486, 0.745)
const ACCENT_PRESS := Color(0.204, 0.408, 0.627)
const ACCENT_SOFT := Color(0.882, 0.933, 0.973)   # 选中浅底          #e1eef8
const ACCENT_SOFT_HOVER := Color(0.827, 0.902, 0.961)

# ---------- 语义色 ----------
const SUCCESS := Color(0.184, 0.627, 0.435)       # 成功 / 开关开     #2fa06f
const SUCCESS_HOVER := Color(0.157, 0.533, 0.369)
const SUCCESS_PRESS := Color(0.133, 0.447, 0.310)

const DANGER := Color(0.839, 0.271, 0.271)        # 危险 / 急停       #d64545
const DANGER_HOVER := Color(0.729, 0.220, 0.220)
const DANGER_PRESS := Color(0.604, 0.180, 0.180)

const WARNING := Color(0.851, 0.541, 0.122)       # 警告              #d98a1f

# ---------- 由上方基色派生的覆盖色 ----------
# 透明度也只在这里定义，ThemeFactory 与自绘控件不写颜色魔法值。
const SELECTION_FILL := Color(ACCENT, 0.35)
const GUIDE_FILL := Color(ACCENT, 0.25)
const TREE_RELATION_LINE := Color(BORDER_STRONG, 0.8)
const DIALOG_SHADOW := Color(0.0, 0.0, 0.0, 0.16)
const SCROLLBAR_GRABBER_HOVER := Color(0.62, 0.66, 0.71)
const SLIDER_TRACK := Color(0.64, 0.68, 0.73)
const DISABLED_TEXT_ALPHA := 0.6
const DISABLED_FILL_ALPHA := 0.4

# ---------- 文件夹拖放区 ----------
const DROPBOX_MIN_H := 108.0       # 未指定时的最小高度
const DROPBOX_BORDER_W := 2.0      # 虚线粗细
const DROPBOX_DASH := 7.0          # 虚线段长
const DROPBOX_GAP := 5.0           # 虚线间隙

# ---------- 圆角 ----------
const RADIUS_SM := 4
const RADIUS_MD := 6
const RADIUS_LG := 8
const RADIUS_PILL := 999       # 胶囊形（引擎会把圆角钳到半高，得到药丸/胶囊外观）

# ---------- 字号 ----------
const FONT_XS := 11
const FONT_SM := 12
const FONT_MD := 14          # 全局默认正文字号
const FONT_LG := 16
const FONT_XL := 20
const FONT_XXL := 24

# ---------- 间距 / 留白（StyleBox content margin） ----------
const PAD_BUTTON_H := 10.0
const PAD_BUTTON_V := 6.0
const PAD_INPUT_H := 8.0
const PAD_INPUT_V := 5.0
const PAD_PANEL := 12.0
const PAD_POPUP := 6.0
const PAD_CARD_V := 10.0        # 卡片内标题与内容的垂直间距（TitledGroup）
const PAD_NAV_H := 12.0
const PAD_NAV_V := 9.0
const PAD_CELL_BUTTON_H := 8.0
const PAD_CELL_BUTTON_V := 3.0

# ---------- 数据表尺寸（TreeTable） ----------
const TABLE_HEADER_H := 30.0
const TABLE_ROW_H := 30.0
const TABLE_PAD := 8.0          # 单元格左右留白
const TABLE_MIN_COL := 40.0     # 列最小宽度
const TABLE_INDENT := 16.0      # 仅用于树表缩进
const TABLE_ARROW_W := 16.0     # 树表展开箭头占位宽度
const TABLE_ACTION_SEP := 6.0   # 单元格里多个按钮之间的间距

# ---------- 滚动条（ScrollBar / ScrollContainer） ----------
# 滚动条的粗细完全由样式盒的最小尺寸决定（= content_margin 左+右）。
# 这是全局粗细；页面统一用 PAGE_GUTTER 预留同样的槽位。
const SCROLLBAR_W := 12.0

# ---------- 主题常量（theme constants，均为 int） ----------
const SEP_SMALL := 6
const SEP_BOX := 8              # HBox/VBox 子项默认间距
const SEP_GRID := 8             # Grid 默认间距
const SEP_TOOLBAR := 14
const SEP_SEPARATOR := 4        # 分隔线留白

# ---------- 共享页面骨架（PageFrame） ----------
const PAGE_MARGIN := 16
const PAGE_MIN_W := 784.0       # 内容列最小宽度（不含右侧 12 px 滚动槽与 32 px 页边距）
const PAGE_MAX_W := 0.0         # 0 = 三页共用可用宽度，不另设上限
const PAGE_GUTTER := SCROLLBAR_W
const PAGE_SECTION_GAP := 10

# ---------- 配置页设置行 / 共享控件尺寸 ----------
const FORM_LABEL_W := 168.0
const FORM_FIELD_GAP := 6
const FORM_FILTER_FIELD_GAP := 12
const FORM_ROW_GAP := 10
const FORM_NOTE_GAP := 6
const FORM_ROOT_GAP := 12
const FORM_GRID_H_GAP := 12.0
const FORM_GRID_V_GAP := 12.0
const FORM_SPIN_MIN_W := 100.0
const FORM_TEXT_MIN_W := 240.0
const FORM_PATH_MIN_W := 360.0
const CONTROL_H := 32.0
const ACTION_FOOTER_H := 36.0
const ACTION_GRID_GAP := 12.0
const ACTION_GRID_V_GAP := 10.0
# 12 栏按钮网格的行容量断点；容量只能是 2 / 3 / 4 / 6，按钮占 6 / 4 / 3 / 2 栏。
const ACTION_GRID_SIX_MIN_W := 1280.0
const ACTION_GRID_FOUR_MIN_W := 1000.0
const ACTION_GRID_THREE_MIN_W := 800.0

# ---------- 工作页 ----------
const WORK_DROP_H := 132.0
const WORK_ACTION_MIN_W := 120.0
const WORK_ACTION_H := 34.0
const WORK_TABLE_MIN_W := 600.0
const WORK_TABLE_COL_STATUS := 112.0
const WORK_TABLE_COL_PROGRESS := 80.0
const WORK_TABLE_COL_ACTION := 248.0
const WORK_TABLE_RATIO := 1.5
const WORK_LOG_RATIO := 2.0
const WORK_STAGE_LABEL_W := 42.0
const WORK_STAGE_BAR_MIN_W := 36.0
const WORK_STAGE_BAR_H := 10.0
const WORK_STAGE_CELL_GAP := 4
const LOG_MIN_H := 132.0        # 日志区（LogView）最小高度 —— 约 6~7 行

# ---------- 导航侧边栏 ----------
const NAV_W := 196.0            # 导航侧边栏宽度
const NAV_PAD := 12.0           # 侧边栏内边距（SidebarPanel 的 content margin）
const NAV_SEP := 6              # 导航项之间的间距（theme constant，int）
const NAV_ITEM_H := 38.0
const STATUS_BAR_H := 30.0
const STATUS_BAR_GAP := 10

# ---------- 窗口（AppShell autoload） ----------
const WINDOW_MIN_W := 1024.0
const WINDOW_MIN_H := 640.0

# ---------- 界面缩放（AppShell / UiScaleOption） ----------
const UI_SCALE_FOLLOW_SYSTEM := 0.0
const UI_SCALE_STEPS := [1.0, 1.25, 1.5, 1.75, 2.0]
const UI_SCALE_MIN := 0.75
const UI_SCALE_MAX := 3.0
