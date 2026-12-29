# 日文轻小说翻译器（Japanese Novel Translator）

<p align="center"><img src="assets/icon.png" width="92" alt="应用图标"></p>

把**整本扫描版日文轻小说图片文件夹**交给它：

```text
图片文件夹
  → NDLOCR-Lite 检测 + 48px 识别（本地，日文竖排 OCR）
  → 振假名/页眉页脚/OCR 噪声清理、段落重建
  → 自动生成术语表（解析完成之后、翻译开始之前；本地解析正文 + 仅日文/中文维基百科）
  → DeepSeek 翻译（`deepseek-flash` / `deepseek-v4-pro`；逐段块校验 + 断点缓存）
  → 简体中文 Markdown（含封面、插图）
```

本项目以整本书为处理单位，保留并改进了竖排日文 OCR、解析与质量设计（唯一产品后端是 NDLOCR-Lite 检测 + 48px 行识别；旧 NDLOCR-Lite 自带 24px 识别与 PaddleOCR 后端已在 2.0.0 移除）。OCR、自动术语表、翻译和段落合并阶段之间仍按书串行；单本内部主翻译按分块、段落合并按批次有界并发（默认各 64，可设为 1 串行或调低）。不包含分章、跨书并发调度、Word/EPUB 流程。桌面界面采用 **Godot 4.7 前端 + Python WebSocket 后端**，基于作者自己的 Godot4GUI 与 DeepScribe 项目。当前版本为 **2.2.0**。

## 版权与使用责任声明

本项目仅提供本地 OCR、文本整理与机器翻译工具，不在仓库中提供、分发、托管或传播任何书籍、扫描图片或译文内容。使用者必须自行确认并保证：自己合法拥有输入材料及生成结果的全部权利，或已取得权利人充分、有效的授权，对相关文本、图片及输出结果享有**完整、独立的支配权**，并确保输入内容、输出内容及数据来源具备合法授权。

严禁将本项目用于任何违法违规用途，包括但不限于盗版传播、未授权批量抓取与搬运、绕过平台限制、诈骗、诽谤以及其他侵害他人合法权益的行为。使用本项目产生的一切行为与后果（包括内容处理、发布、传播、二次分发、商业化使用等）均由使用者独立承担。项目依赖的第三方模型、API、数据与库（包括 OCR、翻译等）的可用性、准确性、稳定性、费用、风控与合规要求由对应服务方负责；因使用或无法使用本项目造成的直接或间接损失，在法律允许的最大范围内，项目作者、贡献者、维护者及分发者不承担责任。团队或组织使用时应自行完成权限管理、日志审计、内容审核、合规评估并建立人工复核流程。

完整条款（包括使用者权利保证、风险责任、GPL 软件许可与文本权利边界）见 [`COPYRIGHT.md`](COPYRIGHT.md)。不同意该声明请勿使用本项目。

## 主要特性

- **输入只接受文件夹**：整本扫描图放在一个文件夹里，按文件名自然顺序处理；GUI 提供“添加文件夹…”和文件夹拖放，没有单文件选择入口。
- **可配置的文件名过滤词库**：按文件名判定页面类型的关键词全部放在 `filename_hints` 配置中，可在 GUI「配置 → 文件名过滤词库」逐类编辑（封面、插图、目录、版权、空白/跳过）或修改 `config.json`。默认词条中 `*cover*`、`*fmatter*` 为不区分大小写的子串匹配，其余英文/数字按整词、日文/中文按子串；`*` / `?` 可作通配。封面与插图页不送入 OCR/翻译、按原页序插入 Markdown；目录/版权/空白页跳过且不输出。保存后再次运行只重新判定受影响的页面，不丢其他页缓存。
- **Godot 4.7 桌面界面**：工作页支持一次拖入多个文件夹、串行排队、状态/进度显示、停止、重试、移除和实时日志；配置页管理 API / OCR / 翻译设置和 DPAPI 密钥；关于页显示后端环境探测结果。配置页在 1024×640 最小窗口下也可完整操作。
- **本地 OCR 解析（NDLOCR-Lite 检测 + 48px 识别）**：用 NDLOCR-Lite 定位文本行、版面与读序，再按原页裁切用 48px 识别模型逐行识别；输出保留每行坐标并记录后端原始读序（`source_index`），主流程直接沿用。疑似振假名只在局部几何证据充分时剥离并写入审查表。运行环境独立，不调用收费 OCR API；`ndlocr48` 是唯一后端。
- **段落重建与页码处理**：识别竖排缩进、短列结尾、对话引号开启，按段落合并；跨页时如果上一页句子未结束，会自动接到下一页。NDLOCR-Lite 已把大部分页码作为 folio 排除，并过滤漏网的低置信孤立数字，避免把页码误当 Markdown 标题。
- **仅 DeepSeek**：只使用 DeepSeek 官方 OpenAI 兼容 Chat Completions 接口，模型固定从 `deepseek-flash`（默认）/ `deepseek-v4-pro` 选择；`api.base_url` 的标准值为 `https://api.deepseek.com`。手工改成完全兼容的 DeepSeek 网关仍可运行，旧的其他供应商/协议设置会在迁移时被重置，不会把请求发到其他厂商。
- **连接测试 / 获取模型**：配置页可「测试连接」（发送最小请求校验地址、Key 与模型，不启动作业）和「获取模型」（从 DeepSeek 的模型列表填入下拉框）；CLI 提供 `--test-connection` / `--list-models`。失败时会区分认证、余额/配额、限流、模型不存在、网络、参数错误等提示。
- **DeepSeek 标准思考设置**：主翻译与自动术语表共用的 `api.reasoning_mode` 只支持 `off` / `low` / `high` / `max`（默认 `max`）。开启思考时发送 `thinking: {"type": "enabled"}` 与 `reasoning_effort: low|high|max`，并省略温度；`off` 发送 `thinking: {"type": "disabled"}`。旧 `auto` 等通用档位在迁移时映射到 `off/low/high`；`reasoning_budget_tokens` 恒为 0（DeepSeek 文档没有预算参数，仅保留旧报告字段）。
- **解析后、翻译前自动生成术语表**：`glossary_generation.enabled` 默认开启。解析完成（`work/document.json` 生成）之后、翻译开始之前，先用本地解析的日文正文挑选候选，再通过 DeepSeek 独立的 Search API（`need_content=true`）检索并读取**仅限 `ja.wikipedia.org` 与 `zh.wikipedia.org`** 的页面正文与摘要；其它网站的结果由程序丢弃。终稿生成后再做一次高风险条目终审（只改指定类别、程序保护人名/地名/作品名等），输出 `work/generated_glossary.json` 与证据审阅报告。手工配置的本书/系列术语表始终优先。
- **可选的模型段落合并（仅分组，不改写译文）**：默认关闭。开启后由主翻译同一 API 与模型或显式选择的第二模型决定相邻短段的自然段分组。合并调用有独立的思考档位（**默认 `high`**，不会继承主翻译的思考档位），输出上限沿用 `api.max_output_tokens`（默认 65536；思考 token 计入上限）；单批输出被截断只回退该批原段落、继续请求其余批次。逐批写日志、每批成功即落盘缓存；相邻批次重叠一个锚点块。模型只返回 JSON 分组，程序严格校验全覆盖和顺序、禁止跨标题/插图，另存布局；失败回退原段落并显式警告。
- **书内并发执行**：主翻译分块和段落合并批次分别支持有界并发（`translation.concurrency` / `paragraph_merge.concurrency`，默认各 64，可设 1–256）。翻译并发不改变提示词、上下文、术语表或思考档位；最终文档块顺序、报告行顺序保持原分块顺序。合并并发仍按原批次顺序拼接锚点分组，失败批仍回退保留原段落；实际并发受分块/批次总数限制。账号级并发额度不等于单请求恒定速率，若出现 429、请求排队或明显变慢可调低并发。
- **通用翻译提示词**：不写死特定作品、卷数或角色名。提示词要求逐块输出并保留 `[BLK:n]`、自然中文化、术语一致，并说明 OCR 错误与引号处理；包含“无可靠依据不得使用他/她”的窄代词规则、对话归属/引号规则以及按上下文理解惯用语/多义词的要求。提示词全文在 [`novel_translator/prompts/ja_zh.json`](novel_translator/prompts/ja_zh.json)（加载/校验在 [`prompting.py`](novel_translator/prompting.py)）；可用自定义提示词路径覆盖。
- **翻译质量闭环**：默认按 9000 日文字符 / 200 段落块切分；只注入当前块命中的术语表，并把**前后各最多 100 个完整原文段落**（原文，不是译文，不按字符截断）作为只读语境。先做块标记、长度、假名、抄原文、重复、中文占比等确定性校验，再逐块检查术语源文残留、别名译名未落实、假名残留和异常英文；发现问题时只把问题块重新编号并定向重译，修复按块验收，无法消除则保留译文并报告待复核。缓存会记下已复核状态。
- **可选人物资料/用语表**：可把人工核实的主要人物、性别依据、关系、称呼、自称/声线等写成 UTF-8 文本，通过 `translation.style_notes_path` / GUI“翻译说明/语气表” / `--style-notes` 注入；模板见 [`examples/character-notes.template.md`](examples/character-notes.template.md)。只手工维护，系统不会自动填写性别。
- **固定样本翻译回归评测（开发工具）**：提供离线基准/快照对照工具，支持 JSON case、预注册 `required_regex`/`forbidden_regex`、源文 SHA-256 校验、人工复核清单和分标签报告；同时提供合成格式示例。真实小说 case 应放在不入库的私有目录。入口见 [`scripts/translation_benchmark.py`](scripts/translation_benchmark.py)。
- **阶段复用**：翻译完成后生成只读的 `work/translation_units.jsonl` 机器译文快照（不含人工校对字段，也不支持导入）；可用 `--reuse-ocr` / `--translate-only` / `--export-only` 复用已有阶段。
- **提示词与上下文可追溯**：内置提示词外部化为版本化 JSON（可自定义提示词与翻译说明/语气表），提示词/说明哈希写入报告与缓存指纹；原文前后段落及其段数也进入缓存指纹与报告。
- **术语表与系列术语**：兼容旧文本格式并扩展 aliases/category/notes/locked；支持系列级术语表；自动生成的术语表（全部 `locked:false`）每次翻译前按开关生成，手工术语表条目不覆盖；另保留可选的翻译后待审候选 JSONL 与显式批准流程。
- **配置与模型可诊断**：`schema_version` 配置迁移、损坏配置备份与显式恢复；OCR 模型文件 SHA-256/大小校验、断点续传与准备入口；每次运行日志按时间戳归档并保留最近 N 份。
- **控制通道安全**：Godot 每次拉起后端生成随机令牌，经受限运行时文件交接，后端认证后才接受命令；无/错令牌与未握手客户端不能读写配置或启动作业。
- **断点续传**：OCR 结果按页缓存，输入图片哈希或 OCR 相关配置变化时才失效；译文按包含源文、术语、模型、提示词内容、温度等指纹缓存到 SQLite，中断后重新运行会复用已译块。
- **导出 Markdown**：同时生成日文原文 Markdown 和中文 Markdown；封面和插图页按原页序插入对应图片，图片复制到独立 assets 目录，中文和日文 Markdown 共用。BMP/TIFF 插图会转成 PNG。
- **产品边界**：不包含分章/章节切分及其 GUI，不包含跨书并发调度、翻译与合并阶段重叠、Word/EPUB；单本内的翻译分块并发和合并批次并发见上。

## 环境要求与安装

- Python 3.12。推荐用 conda 创建最小环境 `novel-translator`；依赖清单在 [`requirements.txt`](requirements.txt)、[`requirements-dev.txt`](requirements-dev.txt)、[`pyproject.toml`](pyproject.toml) 与 [`uv.lock`](uv.lock)。
- Godot 4.7.2 是独立桌面引擎，不是 pip 依赖，需要单独安装。
- 本地 OCR 运行在独立管理的 `.cache/ndlocr48-venv` 中，由安装器创建；检测模型使用 ONNX Runtime CPU，48px 识别在 CUDA 可用时使用 GPU，否则回退 CPU。主环境不安装 Paddle/CUDA/OpenCV/PyTorch。

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_env.ps1
conda activate novel-translator
python scripts\install_ndlocr48.py --device auto
```

`scripts/setup_env.ps1` 会创建或更新 `novel-translator` conda 环境并安装最小依赖与开发工具；已创建的环境可用 `-CheckOnly` 检查。首次运行 `install_ndlocr48.py` 会下载固定版本的 OCR 权重与上游源码并校验，之后可离线使用；详见 [`scripts/install_ndlocr48.py`](scripts/install_ndlocr48.py) 与 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。项目只在本地运行测试，不保留 GitHub Actions workflow。

## 快速开始

### GUI（Godot 4.7）

双击 [`run_gui.bat`](run_gui.bat) 启动。它用 Godot 4.7.2 打开 `godot_gui/` 工程；前端会自动拉起 Python 后端（`godot_gui/backend/main.py`，本地 WebSocket 端口 `8765`）。Godot 未找到时，可用 `GODOT` / `GODOT_EXE` 指定可执行文件，或把 Godot 解压到 `tools\godot\`。Python 解释器按 `NOVEL_TRANSLATOR_PYTHON` → 用户配置 → `project.godot [backend] python` → 项目 `.venv` → 当前 Conda 环境 → 常见 Conda 路径自动发现。

前后端控制通道需要双向认证：每次拉起后端时 Godot 生成 256-bit 随机令牌并写入用户目录下的运行时令牌文件。后端先发一次性 `auth_challenge`，客户端回 `hello` 时只发送 nonce 与 HMAC 证明（不发送原始令牌）；后端验过后回 `hello_ack`，前端校验服务器证明后才发送业务命令。令牌/nonce/proof 不进入命令行、配置、日志或 URL。后端监听 `127.0.0.1`，没有远程访问/账号体系；手工协议调试可显式传 `--dev-no-auth`（默认关闭）。

使用步骤：

1. **准备 OCR 引擎**：运行 `python scripts\install_ndlocr48.py --device auto`；之后可在“关于”页点击“准备 OCR 模型”检查/修复联合引擎模型与运行环境。
2. **配置 API（仅 DeepSeek）**：打开“配置”页，填写 DeepSeek API Key 并保存；也可以使用环境变量 `DEEPSEEK_API_KEY` 或项目根目录 `.env`。点“测试连接”只发送最小请求，不保存配置或启动任务。
3. **加入文件夹**：在“工作”页把整本扫描图文件夹拖入输入框，或点“添加文件夹…”。每个文件夹的第一层应直接包含扫描图。
4. **选择运行选项**：可勾选“失败页跳过并继续”，选择 OCR 方式（复用 OCR / 重新 OCR）和运行模式（正常 / 仅解析 / 仅翻译 / 仅导出）。失败页跳过只处理 OCR 阶段的单页错误，不会跳过翻译 API 错误。
5. **开始任务**：点行内“开始”或“全部开始”。任务由后端严格串行处理，日志区显示当前阶段和输出路径；“停止”/“全部停止”会终止子进程。每个任务加入队列时冻结当前配置快照（不含明文 API Key）。

输出写到输入文件夹旁边的 `<文件夹名>_output`。合成示例 `examples\sample_book` 可用于在不配置 API Key 的情况下试跑“仅解析”；示例图片由脚本合成，不含真实作品内容。

### CLI

只解析：

```powershell
python main.py -i examples\sample_book -o examples\output --parse-only
```

正式翻译（需要 API Key）：

```powershell
$env:DEEPSEEK_API_KEY = "sk-..."
python main.py -i examples\sample_book -o examples\output
```

1.6.0 起只用 DeepSeek：`--model` 只接受 `deepseek-flash` / `deepseek-v4-pro`，`--reasoning-mode` 只接受 `off` / `low` / `high` / `max`；`config.json` 的 `api.base_url` 可手工改成完全兼容的 DeepSeek 网关。

不启动 OCR/翻译，直接检查 API：

```powershell
python main.py --test-connection --model deepseek-flash
python main.py --list-models --json
```

其他常用选项：

```text
--parse-only            只解析，不调用翻译/术语表/搜索 API
--force-ocr             忽略 OCR 缓存，重新识别
--continue-on-page-error 单页 OCR 失败时记录失败页并继续（CLI 默认失败即停；GUI 默认勾选“失败页跳过并继续”）
--reuse-ocr             只复用兼容且齐全的 OCR 缓存，不加载 OCR 引擎
--translate-only        复用 OCR 后重新生成术语表（配置开启时）并翻译导出
--export-only           不调用 OCR/翻译/术语表/搜索 API，仅从缓存 OCR 与机器译文快照重新导出
--check-models          只检查本地 NDLOCR+48px 环境/模型完整性（不下载、不启动 OCR）
--prepare-models        创建/修复 NDLOCR+48px 独立环境并校验模型（可联网）
--ndlocr48-python PATH  指定 NDLOCR+48px 联合虚拟环境的 python.exe（默认 .cache/ndlocr48-venv）
--ndlocr48-device auto|cpu|cuda  选择 48px 识别设备（默认 auto）
--model deepseek-flash|deepseek-v4-pro  覆盖配置中的 DeepSeek 模型
--test-connection       测试当前 API 配置（最小请求，不启动 OCR/翻译）
--list-models           获取当前 API 的可用模型列表
--json                  与 --test-connection/--list-models 一起输出 JSON
--strict                开启严格质量检查
--glossary terms.txt    指定术语表
--series-glossary FILE  系列级术语表（本书术语表覆盖未锁定项）
--extract-glossary      翻译后提取待审术语候选（默认关闭；不自动改正式表）
--auto-glossary         本次开启解析后、翻译前的自动术语表生成（默认按配置，开启）
--no-auto-glossary      本次跳过自动术语表生成（不调用搜索/抓取）
--apply-glossary-candidates FILE  显式批准候选（配 --glossary 目标 JSON；--candidate-ids 可选）
--prompt FILE           自定义提示词 JSON
--style-notes FILE      翻译说明/人物资料文本
--context-paragraphs N  当前分块前后各取最近 N 个完整原文段落作只读上下文（0=关闭，默认 100）
--max-source-chars N    单个翻译分块的最大日文源文字符数（默认 9000）
--max-blocks N          单个翻译分块的最大文本块数（默认 200）
--translation-concurrency N  主翻译同时进行的请求数（1–256，默认 64；1=串行）
--reasoning-mode MODE   主翻译 DeepSeek 思考设置（off/low/high/max；默认 max）
--merge-paragraphs      启用可选模型段落合并（仅分组，不改写译文）
--no-merge-paragraphs   本次关闭配置中的段落合并
--merge-source translation|secondary  合并使用主翻译同 API 或显式第二模型
--merge-model MODEL     第二模型名（deepseek-flash / deepseek-v4-pro；使用第二模型时必须显式给出）
--merge-reasoning-mode MODE  段落合并独立思考档位（off/low/high/max；默认 high）
--merge-batch-blocks N  段落合并每批最多文本块数（1–200，默认 60；后续批次含 1 个重叠锚点）
--merge-concurrency N   段落合并同时进行的批次数（1–256，默认 64；1=串行）
--config config.json    指定配置文件
--debug                 异常时打印堆栈
```

退出码：`0` 成功，`1` 一般错误/缺少 API Key/API 连接或模型获取失败，`2` OCR 质量检查未通过，`130` 被 Ctrl+C 中断。

阶段重跑示例：

```powershell
python main.py -i examples\sample_book -o examples\output --translate-only
python main.py -i examples\sample_book -o examples\output --export-only
```

- `--export-only` 只读 OCR 缓存与机器译文快照，重新导出日文/中文 Markdown、插图和报告，不调用 OCR、翻译、术语表或分组 API，也不需要 API Key；快照缺失、版本过旧或与当前原文/顺序不一致时会明确失败。
- `--reuse-ocr` 不加载 OCR 引擎；缓存缺失或与当前 OCR/质量配置不兼容时会明确失败，并且不静默重跑。
- `--translate-only` 在复用 OCR 并重建解析文档之后、翻译之前，会按配置重新执行自动术语表生成；可用 `--no-auto-glossary` 或 `glossary_generation.enabled=false` 关闭。
- 非翻译导出不会生成中文 Markdown；若输出目录里已有旧的 `<stem>_zh.md`，会改名为 `<stem>_zh.stale.md` 保留并在 warning/`run_summary` 中提示。
- 可选的术语候选批准命令：`python main.py --apply-glossary-candidates work/glossary_candidates.jsonl --glossary terms.json`。

## Godot GUI 架构

- `godot_gui/` 是 Godot 4.7 主工程：入口场景是 `scenes/app.tscn`，页面在 `scripts/pages/`，主题与可复用控件在 `scripts/theme/`、`scripts/ui/`。
- 配置页由 `scripts/ui/config_layout_column.gd` 约束居中列与滚动条槽位；`tests/godot_config_layout_probe.gd` 是离线 Godot 几何探针，配合 `tests/test_godot_ui.py` 检查布局。修改配置页布局后应重跑 `tests.test_godot_ui`。
- 前端通过 `scripts/autoload/net_client.gd` 与本地 WebSocket 后端 `godot_gui/backend/main.py` 通信；协议是 JSON 命令与事件。
- `BackendLauncher` 负责探测 Python 依赖、自动拉起后端、在最后一个前端退出时收尾；`run_gui.bat` 在缺少 Godot 导入缓存时会先自动导入资源。
- 后端持有 `config.json` 与 Windows DPAPI 加密的 API Key，管理严格串行的作业队列，并为每个文件夹启动一个 `novel_translator.godot_worker` 子进程。每个入队任务会冻结一份不含密文的配置快照，API Key 只通过受限进程环境变量传递。
- 配置带顶层 `schema_version`（当前 5）。损坏 JSON、字段类型错误、未知字段/不支持的版本会先备份为 `config.json.bak.<UTC 时间戳>` 并返回 `ConfigError`/`config_error`，不会静默用默认值覆盖。
- Godot 界面模板与控制库基于作者自己的 Godot4GUI 与 DeepScribe 项目。相关许可证说明见 [`godot_gui/THIRD_PARTY_NOTICES.md`](godot_gui/THIRD_PARTY_NOTICES.md)。

## 处理流程

```text
输入文件夹（只扫描第一层图片）
  │
  ├─ 1. 图片扫描与页面分类
  │     文件名命中可配置过滤词库优先；第一页默认作为封面；
  │     其余页面做 OCR 后用文字密度、置信度和图像统计分类。
  │
  ├─ 2. 本地 OCR（NDLOCR-Lite 检测 + 48px 识别）
  │     NDLOCR-Lite 检测/版面/读序（ONNX CPU），48px AR 识别模型逐行识别（PyTorch，auto 选 GPU）；
  │     按 NDLOCR-Lite 版面读序输出行与坐标（记录 source_index），保留引号/逗号/小假名；
  │     保存 work/ocr_raw/page_XXXX.json。ndlocr48 是唯一产品后端。
  │
  ├─ 3. 文本清理与段落重建
  │     移除明确页码与多页重复的短页眉/页脚；过滤低置信 ASCII 噪声；
  │     合并被拆开的标点框；保守校正日文 OCR；按缩进/短列/引号重建段落；
  │     仅当纯假名框比邻近正文列小、位于竖排右侧/横排上方且与正文重叠时才剥离为疑似振假名；
  │     跨页未结束的句子自动合并。
  │
  ├─ 4. 自动术语表生成（解析完成之后、翻译开始之前；可关闭）
  │     只把 work/document.json 的解析日文正文交给模型；Search API 仅允许日文/中文维基百科；
  │     本地正文 + 维基资料 → work/generated_glossary.json + reports/glossary_generation.md/.json。
  │
  ├─ 5. DeepSeek 翻译（仅 deepseek-flash / deepseek-v4-pro；OpenAI 兼容 Chat Completions）
  │     正文段落作为块；按字符数和块数切分；每块通过 [BLK:n] 标记对齐；校验失败自动重试/拆分；
  │     分块按配置有界并发（默认 64）；逐块缓存到 work/translation_cache.sqlite3。
  │
  ├─ 6. 可选段落合并（仅分组，默认关闭）
  │     合并批次按配置有界并发（默认 64）；完成后按原批次顺序拼接锚点分组、应用布局。
  │
  └─ 7. Markdown 导出
        输出 <书名>_zh.md、<书名>_jp.md、<书名>_assets/ 以及 work/reports/ 报告。
```

**明确不包含**：分章/章节切分和对应 GUI、跨书并发调度、翻译与合并阶段重叠仍不存在；所有正文都按一本书连续处理。单本内的翻译分块与段落合并批次支持有界并发。NDLOCR-Lite 检测流程把识别为 folio 的页码排除，并过滤漏网的低置信孤立数字。

## 翻译提示词与校验

内置系统提示词与用户模板位于版本化 JSON [`novel_translator/prompts/ja_zh.json`](novel_translator/prompts/ja_zh.json)，由 [`prompting.py`](novel_translator/prompting.py) 校验加载；`PROMPT_VERSION`、内容 SHA-256、模板来源路径会写入报告和缓存指纹。可用 `translation.prompt_path`（或 `--prompt`）指定自定义 JSON 提示词，用 `translation.style_notes_path`（或 `--style-notes`）附加项目说明/人物资料/语气表；显式配置缺失或格式错误会明确报错，不回退到另一种提示词。内置提示词：

- 适用于任意日文轻小说，不写死特定作品、卷数或角色名；
- 要求用自然的简体中文、轻小说对话节奏，明确引号、省略号、破折号、敬称、拟声词的处理；
- 禁止输出译者注、解释、总结或 Markdown 代码块；
- 强制逐块输出 `[BLK:n]`，不得增删、合并、重排；
- 要求参考当前命中的术语表和前后原文语境，但不得机械替换、不得复述或输出上下文；
- 对 OCR 残缺文本给出“结合上下文修正、不要编造”的规则；
- 只有原文明示、可靠称呼或本书人工资料支持时才使用“他/她”；不得仅凭第一人称自称、语气、口癖、名字或印象推断；依据不足时优先写人名、用不点明性别的表达或自然省略。

程序侧对每个翻译分块做确定性校验：

| 校验 | 说明 |
|---|---|
| 块标记 | `[BLK:0]..[BLK:n-1]` 必须完整、顺序正确、无重复/多余块 |
| 空块 | 译文块不能为空 |
| 长度比例 | 译文/源文有效字符数明显过短或过长会失败 |
| 假名残留 | 译文里假名过多会失败 |
| 抄原文 | 检测译文是否复制了源文行 |
| 模型说明 | 检测“以下是翻译”“如需调整”等多余文字 |
| 异常重复 | 保守检测相邻不同原文产生完全相同的译文、连续重复句子/长 n-gram；正常拟声词/短句不误判 |
| 中文占比 | 长译文中汉字占字母（汉字+拉丁字母）比例过低会失败；纯标点/数字不参与 |

基础校验通过后还有一层**逐块一致性修正**：保守检查未落实的术语、别名译名缺失、两个及以上假名残留、原文未出现的五字母以上小写英文词；只重发被标出的段落，保留原格式契约并重新通过基础校验。修复按块验收，无法消除则保留译文并报告待复核。

### 人物资料/用语表与代词边界（可选）

可用现有的 `translation.style_notes_path`（GUI“翻译说明/语气表”输入框或 CLI `--style-notes`）提供一本人工核实的资料文本，模板见 [`examples/character-notes.template.md`](examples/character-notes.template.md)。建议只记核心人物的可靠性别与依据、关系、称呼、自称/声线、易混项，并明确“自称和口癖只作声线，不作性别依据”。资料由用户手工维护，程序不会从原文、自动术语表或模型输出自动填写性别；自动术语表中 `Person.notes` 不是经过核实的人物卡。

### 自动术语表（解析后、翻译前）

`glossary_generation.enabled` 默认开启；GUI 在“翻译设置”里显示该开关，CLI 可用 `--no-auto-glossary` / `--auto-glossary` 覆盖配置。正常模式和“仅翻译”在解析文档生成后、翻译 API 开始前执行；“仅解析”“仅导出”跳过。

- **本地输入只有解析文字**：只把 `document.text_blocks()` 的日文正文送给模型；候选的 `source`/`aliases` 最终必须在解析正文中逐字（忽略空白）匹配，否则丢弃。
- **提示词**：使用 [`novel_translator/prompts/glossary_generation_zh.json`](novel_translator/prompts/glossary_generation_zh.json) 的三阶段提示词。联网查询**仅限日文维基百科与中文维基百科**；不引用其他网站、不编造链接。
- **联网限制**：使用 DeepSeek 独立 Search API（`need_content=true`），每个搜索词由程序追加 `site:ja.wikipedia.org OR site:zh.wikipedia.org`；结果经过严格主机白名单。当前版本不调用 Fetch API。
- **输出**：`work/generated_glossary.json`（可直接读取的七字段术语表，全部 `locked:false`）与 `work/reports/glossary_generation.json/.md`；不会覆盖手工 `translation.glossary_path`。失败时在翻译开始前停止并保留已解析的 OCR/文档。
- **与手工术语表合并**：系列术语表与本书术语表先合并，然后自动术语表只在所有 `source`/`aliases` 都不与手工条目冲突时追加；手工条目永远优先。

### 原文前后段落上下文（只读）

`translation.context_paragraphs` 默认 100：对每个翻译分块，取前面最近 N 个和后面最近 N 个完整原文段落作为只读上下文（0=关闭，范围 0–500）。上下文只来自当前日文原文，不取译文、不按字符截断、不带 `[BLK:n]` 标记；程序提示模型不得翻译或复述。上下文遇到标题或插图时带有可见分隔标记。上下文内容和段数进入缓存指纹与报告，修改后会安全 miss。

### 固定样本翻译回归评测（开发工具）

[`scripts/translation_benchmark.py`](scripts/translation_benchmark.py) 读取冻结 case JSON 与已有 `work/translation_units.jsonl` 快照，做完全离线的回归比较：校验源文 SHA-256、逐 case 执行预注册 `required_regex` / `forbidden_regex` 硬约束、附带基础审计、输出 JSON/Markdown 报告，并把人工复核项单列。公共逻辑在 [`novel_translator/translation_benchmark.py`](novel_translator/translation_benchmark.py)，合成格式示例在 [`examples/translation_benchmark.example.json`](examples/translation_benchmark.example.json)。真实小说 case 只应放在不入库的私有目录；格式审计通过不等于语义正确。

可选的严格质量检查（CLI `--strict`，GUI 在“配置”页勾选“严格质量检查”）只针对 OCR：

- 低置信度页不会自动增强重识别：首次识别后直接标成 `blocking_review`，避免自动放行漏字页；
- 明显偏短的正文页若置信度/文本合理性正常，只标为不阻断的 `short_page`（通常是章节/卷尾边界），存在异常时才标 `length_review`；
- 行级最低置信、低置信行数与装饰行（如 `＊ ＊`、`──`）只写入 `ocr_quality.md` 与 manifest 作为弱提示，不自动删除文字或触发重识别，也不会单独生成 `ocr_retry.csv` 行；带引号的静默台词（如 `「……」`）不算装饰行；
- 严格模式会在翻译前停止，并生成/提示 `work/reports/ocr_retry.csv`；人工确认后把对应行 `decision` 改成 `accept`，再次运行即可放行；
- 关闭严格模式时流水线继续执行，但在质量报告和运行摘要中保留提示。

## 输出结构

假设输入文件夹叫 `mybook`，输出文件夹是 `<输出目录>/mybook_output`：

```text
mybook_output/
├─ mybook_zh.md                    简体中文 Markdown（含图片）
├─ mybook_jp.md                    日文原文 Markdown（含图片）
├─ mybook_assets/                  按页序重命名的封面/插图资源
│  ├─ page_0001_cover.jpg
│  └─ page_0003_illustration.jpg
└─ work/
   ├─ manifest.json                页面分类、缓存指纹、OCR 指标、复核状态
   ├─ document.json                文本块与图片块结构（调试/核对）
   ├─ translation_cache.sqlite3    翻译分块缓存
   ├─ translation_units.jsonl      只读机器译文快照（schema 2，供仅导出复用；不支持人工校对）
   ├─ paragraph_layout.json        可选段落合并的版本化布局（仅分组，不改写译文）
   ├─ paragraph_layout_cache.json  已验证分组的独立缓存
   ├─ glossary_candidates.jsonl    可选的待审术语候选
   ├─ ocr_raw/page_0002.json       最终使用的 OCR 行（坐标、置信度、文字、原始读序）
   ├─ ocr_text/page_0002.txt       清理并排序后的逐页文本
   ├─ logs/run.log                 本次运行日志（GUI 日志区也显示）
   ├─ logs/run_<UTC时间戳>.log     历史运行日志（按 runtime.log_keep 保留）
   └─ reports/
      ├─ ocr_quality.md            OCR 质量、待复核页、短页与行级提示、页类型统计
      ├─ ocr_retry.csv             待复核页明细，可填 decision=accept
      ├─ ruby_candidates.csv       被剥离的疑似振假名（附局部证据）
      ├─ ocr_corrections.csv       OCR 校正记录
      ├─ margin_lines.csv          被移除的页码/重复页眉页脚
      ├─ ocr_noise.csv             被过滤的噪声框
      ├─ failed_pages.csv          失败页（page/file/stage/reason/retryable）
      ├─ translation_audit.csv/.md 翻译校验报告
      ├─ paragraph_merge.json      可选段落合并摘要（启用时）
      └─ run_summary.json          本次运行的汇总 JSON
```

默认输出目录是输入文件夹同级的 `<输入文件夹名>_output`。图片链接使用相对路径，移动整个输出目录即可保持图片可见。只有整页级的封面/插图页会被插入 Markdown；正文页内部嵌入的小图不会被单独抠出来；目录页、版权页、空白页不输出。

## 配置

配置文件默认是项目根目录的 `config.json`（设置 `NOVEL_TRANSLATOR_DATA_DIR` 后默认变为 `<该目录>/config.json`），CLI 可用 `--config` 或 `NOVEL_TRANSLATOR_CONFIG` 指定。首次运行时如果没有该文件就用默认值，保存设置时自动创建。示例见 [`assets/config.example.json`](assets/config.example.json)。读取时校验 `schema_version` 与字段类型；损坏时先备份再报可读错误，GUI 必须用户显式确认“备份并恢复默认配置”，不会自动覆盖。

常用字段：

```json
{
  "schema_version": 5,
  "api": {
    "provider": "deepseek",
    "protocol": "openai_chat",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-flash",
    "temperature": 0.35,
    "max_output_tokens": 65536,
    "timeout_seconds": 180,
    "retries": 3,
    "max_retry_wait_seconds": 60,
    "reasoning_mode": "max",
    "reasoning_budget_tokens": 0
  },
  "ocr": {
    "backend": "ndlocr48",
    "ndlocr48_python": "",
    "ndlocr48_device": "auto",
    "confidence_threshold": 0.82,
    "text_ratio_threshold": 0.65,
    "min_reference_chars": 260,
    "strip_ruby": true,
    "ruby_width_ratio": 0.72,
    "strict_gate": false
  },
  "filename_hints": {
    "cover": ["*cover*", "hyoushi", "front", "表紙", "表纸"],
    "illustration": ["illust", "illustration", "insert", "color", "colour", "kuchie", "*fmatter*", "口絵", "挿絵", "插画", "插图"],
    "toc": ["toc", "contents", "mokuji", "目次"],
    "copyright": ["copyright", "colophon", "okuduke", "奥付"],
    "blank": ["blank", "白紙", "白纸"]
  },
  "translation": {
    "max_source_chars": 9000,
    "max_blocks": 200,
    "concurrency": 64,
    "context_paragraphs": 100,
    "glossary_path": "",
    "series_glossary_path": "",
    "prompt_path": "",
    "style_notes_path": "",
    "extract_glossary": false
  },
  "glossary_generation": {"enabled": true},
  "paragraph_merge": {
    "enabled": false,
    "api_source": "translation",
    "provider": "deepseek",
    "protocol": "openai_chat",
    "base_url": "https://api.deepseek.com",
    "model": "",
    "reasoning_mode": "high",
    "reasoning_budget_tokens": 0,
    "batch_blocks": 60,
    "concurrency": 64
  },
  "runtime": {"log_keep": 20}
}
```

- `api_key_encrypted` 由 GUI/DPAPI 写入，不是人工填写字段；不要手动把明文 Key 填到 JSON 里。
- `api.provider` / `api.protocol` 恒为 `deepseek` / `openai_chat`；`api.model` 只接受 `deepseek-flash` / `deepseek-v4-pro`。`api.max_retry_wait_seconds`（0–3600）限制单次重试等待。
- `api.reasoning_mode`（默认 `max`，可为 `off` / `low` / `high` / `max`）同时控制主翻译和自动术语表；`api.reasoning_budget_tokens` 恒为 0。
- `glossary_generation.enabled` 默认 true，控制解析后、翻译前的自动术语表生成。
- `translation.concurrency` / `paragraph_merge.concurrency` 分别控制书内翻译分块和合并批次的并发上限，默认 64，允许 1–256；1 为串行。实际并发不超过分块/批次总数。DeepSeek 账号并发限制为 `deepseek-flash` 2500 / `deepseek-v4-pro` 500（账号级、与 API Key 无关），但并发额度只是允许同时在途、不等于单请求速率恒定；若持续出现 429、排队或请求变慢应降低该值。
- `paragraph_merge.enabled` 默认关闭；`api_source` 可为 `translation` 或 `secondary`；`reasoning_mode` 默认 `high`，可选 `off/low/high/max`；输出上限沿用 `api.max_output_tokens`。
- `ocr` 只保留 `backend`（固定 `ndlocr48`）、`ndlocr48_python`、`ndlocr48_device` 以及质量/报告字段 `confidence_threshold` / `text_ratio_threshold` / `min_reference_chars` / `strip_ruby` / `ruby_width_ratio` / `strict_gate`。
- 修改模型、基础地址、温度、提示词、源文或命中的术语表会让对应翻译缓存失效；报告会记录模型、协议、提示词哈希、上下文段数与思考设置。
- **两种“缓存命中”要区分**：`cache_hits` / `translation_audit.csv` 的 `cache_hit` 表示复用已缓存译文（0 次请求）；`usage.prompt_cache_hit_tokens` 是供应商对输入前缀 token 的自动缓存统计，不会跳过本应用的分块翻译请求。
- NDLOCR 检测模型存放在 `%LOCALAPPDATA%\ndlocr-lite\models\v2`；48px 权重/字典在项目 `.cache/ocr48-models/`，固定上游源码在 `.cache/ocr48-upstream/`，可用 `NOVEL_TRANSLATOR_OCR48_MODEL_DIR` / `NOVEL_TRANSLATOR_OCR48_UPSTREAM_DIR` 覆盖。`runtime.log_keep` 为保留运行日志份数（含当前 `run.log`，0=不留历史）；`translation.extract_glossary` 默认关闭。

### 文件名过滤词库

`filename_hints` 控制 OCR 前的文件名页面判定，五类字段按以下顺序匹配，先命中者优先：`cover` → `illustration` → `toc` → `copyright` → `blank`。每个字段是一组字符串词条：

- 对文件名（去掉扩展名的 stem）不区分大小写匹配；
- 词条含 `*` 或 `?` 时对整个文件名 stem 做通配匹配；需要子串匹配时用 `*词条*` 包住；
- 不含通配符时，英文/数字按整词匹配，日文/中文按子串匹配；
- 可在 GUI 配置页「文件名过滤词库」逐类编辑（词条以逗号分隔）或直接改 `config.json`；
- 命中 `cover` / `illustration` 的页面按图片页导出（不 OCR/翻译）；`toc` / `copyright` / `blank` 跳过且不输出；没有任何词条命中时，第 1 页仍按原规则作为封面，其余页面进入 OCR 后再分类。

修改并保存词库后，再次运行会逐页重新计算 `hint_kind`，只重置判定结果发生变化的页面。若词库变化会改变已有页面的分类，`--reuse-ocr` / `--translate-only` / `--export-only` 会明确拒绝并要求先正常运行一次。词条会自动去除首尾空白、按不区分大小写去重；每类最多 200 条、单条最多 120 字符。

### 翻译 API：仅 DeepSeek

| 项目 | 值 |
|---|---|
| `api.provider` | `deepseek`（不可切换） |
| `api.protocol` | `openai_chat`（OpenAI 兼容 Chat Completions） |
| `api.base_url` | `https://api.deepseek.com`（标准值；手工可改完全兼容的 DeepSeek 网关） |
| `api.model` | `deepseek-flash`（默认）/ `deepseek-v4-pro` |
| API Key 环境变量 | `DEEPSEEK_API_KEY` |

- Chat Completions：`POST {base_url}/chat/completions`，`Authorization: Bearer`；模型列表 `GET {base_url}/models`。
- 思考：默认开启；`reasoning_effort` 默认 `max`（服务端未传该字段时默认 `high`）；可选 `low` / `high` / `max`，`off` 关闭。开启思考时不发送 `temperature`。
- 自动术语表检索使用同一 Key 的 `POST /v1/tools/search`（`need_content=true`）；当前版本不调用 Fetch。
- GUI 的“API 供应商”“API 协议”是固定只读项；CLI 的 `--provider` / `--protocol` / `--base-url` 已移除。配置文件中旧的非 DeepSeek 供应商/协议设置会在迁移时重置，不会把请求发到其他厂商。

### 思考 / 推理模式

`api.reasoning_mode`（GUI 配置页“思考模式”）只取 DeepSeek 文档的四个标准值：

| 值 | 请求字段 | 说明 |
|---|---|---|
| `low` | `thinking.enabled` + `reasoning_effort: "low"` | 省略 `temperature` |
| `high` | `thinking: {"type":"enabled"}` + `reasoning_effort: "high"` | 省略 `temperature` |
| `max`（默认） | `thinking.enabled` + `reasoning_effort: "max"` | 省略 `temperature` |
| `off` | `thinking: {"type":"disabled"}` | 非思考；此时温度才生效 |

- `api.reasoning_budget_tokens` / `paragraph_merge.reasoning_budget_tokens` 恒为 0（仅为兼容旧配置/报告保留）。
- 旧 `auto` → `off`（历史映射），`minimal` → `low`，`medium` / `xhigh` → `high`；未知值回退当前默认 `max`。
- 档位进入翻译块指纹、报告和 `translation_units.jsonl`；`--test-connection` 的最小探测使用关闭思考的请求形状以节省费用。

### 段落合并（可选）

翻译仍以段落块为单位，保持 `[BLK:n]` 契约、确定性审计和机器译文缓存不变。轻小说中“一行一句”的短段落不一定适合中文排版时，可以在翻译完成后额外运行一次“只决定分组”的模型调用：

- 默认 `paragraph_merge.enabled=false`。GUI 配置页“段落合并（可选）”可勾选启用；CLI 用 `--merge-paragraphs`（或 `--no-merge-paragraphs` 临时关闭）。
- `api_source="translation"`：沿用主翻译的 DeepSeek 模型；`api_source="secondary"`：必须显式填写 `paragraph_merge.model`。合并调用的 `paragraph_merge.reasoning_mode` 独立于主翻译，默认 `high`，可显式选 `off/low/high/max`；输出上限沿用 `api.max_output_tokens`（默认 65536）。
- 每批最多 `batch_blocks` 个编号（含批首锚点）。批次先按连续正文 run 切分，标题/插图是硬边界，因此 run 剩余块数不足时会形成较短批次；这是预期的分批结果。单批因输出上限被截断时只回退该批原段落并继续后续批次。
- 合并批次按 `paragraph_merge.concurrency` 有界并发（默认 64）；批间无提示词依赖，结果按原批次顺序拼接锚点，失败批不缓存、回退保留原段落。并发不会改变合并提示词、思考档位或输出上限。
- 只把非标题的连续正文块送模型，输入是已翻译文本和原始 `block_id`；每个标题和每个插图页都是硬边界。模型只能返回 `{"groups":[[编号,...], ...]}`，不能返回或改写译文。解析会严格校验 JSON、全覆盖、无重复/遗漏、顺序正确、组内连续；格式不对只重试一次，仍失败则该批回退为原始单块段落并记录日志/警告/报告。
- 分组只在**中文 Markdown** 渲染时应用；日文原文和机器译文内容不变。
- **跨批锚点重叠**：每个连续正文 run 之后每一批的开头是上一批的最后一块（锚点），再接新块，整批仍最多 `batch_blocks` 个编号；模型看到锚点与后续块同组时把两侧组续成更大段落。摘要/报告记录 `overlap_joins`。
- 结果落盘为 `work/paragraph_layout.json` 与 `work/paragraph_layout_cache.json`；修改译文、模型、合并思考设置或提示词版本会 miss；失败批次不缓存。`--export-only` 只回放已有布局；布局缺失、损坏或不一致时会明确失败。
- 第二模型与主翻译同为 DeepSeek，默认沿用主翻译 Key；需要独立 Key 时可在环境中设置 `NOVEL_TRANSLATOR_MERGE_API_KEY`。

### 术语表

可选。旧式纯文本 UTF-8 仍兼容，每行一条：

```text
示例原文 → 示例译名
サンプル語 → 示例词
例 人名	示例人名
```

- 支持 `→`、`=>`、`->` 或 Tab 分隔；`#` 开头为注释；支持 `<ruby>...</ruby>` 形式的原文（程序会取 base）；
- 只有**当前翻译分块**里出现原文词条的条目才会注入提示词，避免整本词表塞入上下文；
- 通过 CLI `--glossary` 或修改 `config.json` 的 `translation.glossary_path` 使用；GUI 可在“配置”页的“术语表路径”中填写；
- 若路径是相对路径，依次尝试当前目录、项目根目录、输入文件夹。

推荐使用版本化 JSON 术语表（`.json`）以保存扩展字段：

```json
{
  "schema_version": 1,
  "entries": [
    {
      "source": "サンプル語",
      "target": "示例词",
      "aliases": ["サンプル語ちゃん"],
      "category": "Person",
      "notes": "示例条目",
      "locked": true
    }
  ]
}
```

- 仍只把当前翻译分块里命中 `source` 或任一 `aliases` 的条目注入提示词；`locked` 只影响系列合并与候选批准，不会增加注入范围。
- `translation.series_glossary_path`（或 `--series-glossary`）先加载系列表，再用本书术语表覆盖未锁定项；`locked` 系列条目不可覆盖。若含扩展字段，必须保存为 `.json`。
- `translation.extract_glossary` 默认关闭；开启（或 `--extract-glossary`）后翻译完成时按块额外调用模型提取候选，写入 `work/glossary_candidates.jsonl`，不会自动修改正式术语表。
- 批准候选需显式执行 `python main.py --apply-glossary-candidates work/glossary_candidates.jsonl --glossary terms.json`；新来源才加入，已有条目不会被覆盖，锁定冲突会明确计数。
- **自动术语表**：默认在解析后、翻译前生成 `work/generated_glossary.json` 与证据报告；手工 `translation.glossary_path` / `translation.series_glossary_path` 始终优先。术语表跟随具体小说的输出目录，不存放在仓库根目录。

## API Key 的处理

- 只用 DeepSeek。GUI 里填写的 Key 使用 Windows DPAPI 加密后保存进 `config.json` 的 `api.api_keys_encrypted["deepseek"]`（只有当前 Windows 用户可解密）；`api.api_key_encrypted` 是旧的单 Key 镜像。旧配置首次读取时会自动迁移旧 Key 到 `api_keys_encrypted["deepseek"]`。
- 可在“配置”页单独点“保存密钥”，或在输入框非空时点“保存配置”一并保存；“清除已保存密钥”只清除 DeepSeek 的 Key。
- GUI 任务优先级：已保存的 DeepSeek Key > `DEEPSEEK_API_KEY` 环境变量（后端启动 worker 时通过 `NOVEL_TRANSLATOR_API_KEY` 传递已保存 Key，只在进程环境里，不落盘、不进日志）。
- CLI 优先级：`DEEPSEEK_API_KEY` 环境变量 > 已保存的 DeepSeek Key；`--test-connection` / `--list-models` 同样如此。
- `.env` 放在项目根目录，可由 `python-dotenv` 读入 `DEEPSEEK_API_KEY`。
- 后端只向前端回传 `has_key` / `key_ok` / `stored_key_states` 与 `env_key_providers`，不传回密文/明文；测试连接/获取模型的请求也不回传 Key；日志会对 Key 做脱敏，Key 不会写入报告或 Markdown。
- 非 Windows 平台不能使用 DPAPI 保存，请使用环境变量。控制通道访问令牌与 API Key 完全无关：令牌由 Godot 每次运行生成到用户目录的运行时文件，后端只在内存使用。

## 安装与依赖

[`requirements.txt`](requirements.txt)：

```text
httpx>=0.27
Pillow>=10.0
python-dotenv>=1.0
numpy>=1.24,<2.4
websockets>=12
```

[`requirements-dev.txt`](requirements-dev.txt) 另含 `ruff==0.17.7`、`uv==0.14.0`（`scripts/check_release.py` 需要 `python -m uv lock --check`）。`websockets` 是 Godot 后端依赖；`httpx` 同时用于翻译客户端和 Godot 后端的连接测试/模型获取。`godot_gui/backend/requirements.txt` 列出后端自身需要的包。Godot 4.7.2 是独立安装的桌面引擎，不属于 pip 依赖。

本地 OCR 是独立管理的 `.cache/ndlocr48-venv`（由安装器用持久 base Python 创建，固定 `ndlocr-lite==2.0.0`、`torch==2.14.1+cu126`（GPU）或 CPU 构建等），不写入主 `uv.lock`。检测用 ONNX Runtime CPU，48px 识别用 PyTorch；`--device auto` 在驱动报告 CUDA >= 12.6 时选择 GPU 构建，`ocr.ndlocr48_device=auto` 在运行时无 CUDA 时回退 CPU。

## 测试

```powershell
conda activate novel-translator
python -m unittest discover -s tests -p "test_*.py" -v
```

如果 Godot 4.7 不在默认路径，运行测试前可设置环境变量 `GODOT_CONSOLE_EXE`（优先）或 `GODOT_EXE` 指向可执行文件。

当前有 352 个单元测试，全部不访问外部网络和真实 API（不加载真实 GPU/OCR 模型；无 OpenCV 的主环境会按设计跳过 1 项 48px 裁切测试）。覆盖配置与 DPAPI、图片扫描与清单缓存、OCR 读序/振假名/质量、文本清理与段落重建、提示词与确定性审计、自动术语表、DeepSeek 请求与重试、翻译分块/合并批次并发与缓存线程安全、阶段复用与故障隔离、Godot UI 契约与无头冒烟、WebSocket 后端协议等。项目只做本地测试，不保留 GitHub Actions workflow。

## 已知限制

- 输入文件夹只读取**第一层**图片，支持 `jpg/jpeg/png/webp/bmp/tif/tiff`，没有递归扫描子目录。若第一页没有被文件名明确标成别的类型，默认视为封面而不做 OCR。
- 插图判断是启发式：页面画面占比高且可识别文字很少时才会归为插图；正文页内的嵌图不会自动提取。颜色页/黑白插图上如果带大量文字，可能仍会被当成正文页处理。
- 文件名过滤词库默认规则中 `*cover*` / `*fmatter*` 按子串、不区分大小写匹配，普通单词也可能命中；可在配置页修改。
- 段落重建基于 OCR 几何（缩进、短列、引号）和标点，不是版式分析模型；遇到非常规排版仍需查看 `work/ocr_text` 与报告。合成示例是简易竖排版面，真实轻小说的缩进/分栏通常更标准，但 OCR 漏标点、误缩进仍可能造成少量段落边界误差。
- 几何振假名剥离只处理纯假名、局部尺寸更小、位于竖排正文右侧或横排正文上方、与正文行重叠且邻近的框；证据不足（孤立小框、同尺寸假名台词、带引号台词）时保守保留在正文。不做文本级假名自动删除。
- 不提供分章/章节边界检测、OCR 并发、跨书并发调度、翻译与合并阶段重叠、Word/EPUB 导出和完整术语表编辑器/审批 GUI；自动术语表生成是解析后、翻译前的串行阶段。
- 页眉/页脚只在短标签于多页同一顶端/底端边缘重复出现时自动移除，页码只按明确数字模式移除；单页孤立标签或无法确认的页边文字会保守保留在正文中。
- CLI 每次处理一个文件夹；GUI 可以一次加入多个文件夹，由后端严格串行排队，输出目录各自独立。
- 只允许 DeepSeek 标准模型 `deepseek-flash` / `deepseek-v4-pro`；连接测试会实际发送一个很小的生成请求（可能产生极少量 token 费用），不写缓存、不启动作业。
- 默认只使用单 DeepSeek Key（`api_keys_encrypted["deepseek"]` 或 `DEEPSEEK_API_KEY`）；没有实现每分钟请求节流或多 Key 轮换/冷却。主翻译与自动术语表默认 `reasoning_mode=max`，可选 `off/low/high/max`；思考 token 计入最大输出，可能增加成本/延迟。并发默认 64 只是应用侧同时在途上限；服务端可能排队或使单请求变慢，建议在 429/延迟异常时调低。
- 自动术语表默认在每次进入翻译阶段时重新生成（上次的 `generated_glossary.json` 会被覆盖）；Search 按成功请求计费，生成的 token 也会计费；联网检索结果仅限日文/中文维基百科。
- 段落合并是可选的“仅分组”后处理，不能修改/润色译文，也不会自动判断哪种模型最好；默认关闭，开启后要抽查中文 Markdown 段落判断。它是额外 API 调用，使用独立缓存；`--export-only` 只回放已有布局，设置或译文变化后必须先用普通/`--translate-only` 运行重新生成布局。
- 合并并发下“连续普通失败”仍按原批次索引排序判断（截断不计数也不清零），发现失败链后会暂停继续派发；但已发出的请求不能撤回，且较早批次的失败返回前，后续成功批可能先补上空闲并发位，因此实际请求数可能多于严格串行早停。失败批仍逐批回退并告警，布局顺序不受影响。
- Godot 桌面界面需要 Godot 4.7.x；启动时会对非 4.7 引擎给出警告。项目未提供把解释器、Godot 与模型全部打成一个离线安装包的发行版；新机器仍需安装依赖并运行一次 `ndlocr48` 安装/准备流程。
- 后端只监听 `127.0.0.1:8765`，面向本地单用户；控制通道有每次运行令牌认证，但没有远程访问/账号体系。`--dev-no-auth` 仅供显式本地调试。
- 校对稿功能（人工译文覆盖、校对稿导入、旧校对稿备份）已移除；`work/translation_units.jsonl` 只保存程序生成的机器译文快照供重导出，旧版含人工字段的文件会被拒绝而不是套用。
- 不做自动增强重识别：低置信度/异常短页/短页提示写入 `ocr_retry.csv`、manifest 与 `ocr_quality.md` 供人工复核，行级弱提示只写入 manifest 与 `ocr_quality.md`；`blocking_review` 在严格模式下填 `decision=accept` 或关闭严格门放行；`short_page` 与行级提示不阻断。不会放大/锐化/二值化重跑，也不会自动删除低分行或装饰行。
- 代词规则只是减少“无依据就默认男性”的已知失败路径，不能保证所有人物关系、性别、长定语或语义正确；人物资料需人工维护且不自动生成。固定样本回归集是开发集，不是训练集、金标准全文或跨书准确率证书。
- 本地 OCR 不调用 DeepSeek OCR API。48px 模型并非“所有字都正确”：仍可能有个别空格、箭头、弯引号、装饰页/分隔线误识；低分行不等于必错，暂未实现自动回退，这些行需人工复核。
- `ndlocr48` 的检测用 CPU/ONNX，48px 识别在独立 venv 中用 PyTorch；`auto` 在不可用时回退 CPU，独立 venv 含 CUDA 运行时和 NDLOCR-Lite，体积较大；主环境保持最小依赖。

## 项目结构

```text
Japanese-novel-translator/
├─ main.py                    CLI 入口
├─ run_gui.bat                Godot GUI 启动脚本
├─ run_cli.bat                CLI 启动脚本
├─ version                    共享版本号
├─ pyproject.toml             依赖元数据与测试 extra
├─ uv.lock                    跨平台依赖锁文件
├─ LICENSE / COPYRIGHT.md / THIRD_PARTY_NOTICES.md / CHANGELOG.md / README.md
├─ godot_gui/                 Godot 4.7 工程、页面、主题、WebSocket 后端
├─ novel_translator/          OCR→清理→术语表→翻译→导出、配置、审计与报告
├─ scripts/
│  ├─ setup_env.ps1           创建/更新 conda 环境并安装依赖
│  ├─ install_ndlocr48.py     安装独立 OCR 环境与固定版本权重/源码
│  ├─ check_release.py        只读发布检查
│  └─ translation_benchmark.py 离线回归评测入口
├─ assets/                    图标、配置示例
├─ examples/sample_book/      合成示例图片（不含真实作品内容）
├─ examples/character-notes.template.md  人工人物资料/用语表模板
├─ examples/translation_benchmark.example.json  合成评测基准格式示例
├─ requirements.txt / requirements-dev.txt
├─ tests/                     单元测试、Godot 与后端协议测试
└─ README.md
```

## 配套项目与第三方致谢

- [NDLOCR-Lite](https://github.com/ndl-lab/ndlocr-lite)：日本国立国会图书馆的本地日文书籍 OCR（CC BY 4.0；布局模型另见 DINOv3 许可）；本项目以独立虚拟环境和子进程方式调用，未复制其代码。
- [manga-image-translator](https://github.com/zyddnys/manga-image-translator)：48px OCR 模型与网络定义（代码 GPL-3.0，权重为上游 Modified MIT）；本项目在独立缓存中下载固定版本并调用，不复制进仓库。
- [PaddleOCR / PaddleX](https://github.com/PaddlePaddle/PaddleOCR)：历史来源/对照参考；依赖与后端已在 2.0.0 移除。
- DeepSeek API：翻译模型服务。
- **Godot4GUI / DeepScribe**：作者自己的 Godot 4 桌面应用模板与 Godot 前端 / Python WebSocket 后端项目；本项目沿用其界面与控制库架构并二次开发，许可证说明见 [`godot_gui/THIRD_PARTY_NOTICES.md`](godot_gui/THIRD_PARTY_NOTICES.md)。
- Windows DPAPI 方案沿用作者 DeepScribe 项目的经验。

## 许可证

本项目按 **GPL-3.0-or-later** 发布，许可证全文见 [`LICENSE`](LICENSE)；使用本工具处理文本、图片及输出结果前请阅读 [`COPYRIGHT.md`](COPYRIGHT.md)；变更见 [`CHANGELOG.md`](CHANGELOG.md)。直接依赖、模型、Godot 模板及参考项目的许可说明见根 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) 与 [`godot_gui/THIRD_PARTY_NOTICES.md`](godot_gui/THIRD_PARTY_NOTICES.md)。发布前请运行 `python scripts/check_release.py`。
