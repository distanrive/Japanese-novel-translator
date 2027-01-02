# 日文轻小说翻译器（Japanese Novel Translator）

<p align="center"><img src="assets/icon.png" width="92" alt="应用图标"></p>

把**整本扫描版日文轻小说的图片文件夹**识别成文字，用 DeepSeek 翻译成简体中文，并导出带插图的 Markdown。当前版本 **2.5.0**。

- **输入**：一个文件夹，第一层直接放扫描图（`jpg/jpeg/png/webp/bmp/tif/tiff`）。
- **输出**：输入文件夹旁边的 `<文件夹名>_output/`，包含日文原文和中文 Markdown、插图资源、逐页缓存与质量报告。
- **处理顺序**：图片扫描 → 本地 OCR → 文本清理与段落重建 → 自动术语表（可关）→ DeepSeek 翻译 → 可选段落合并（仅分组）→ Markdown 导出。
- **运行方式**：Godot 4.7 桌面界面，或命令行（CLI）。

> 使用前请阅读 [版权与使用责任声明](#版权与使用责任声明) 与 [`COPYRIGHT.md`](COPYRIGHT.md)。项目按 GPL-3.0-or-later 发布。

## 界面预览

| 工作页 | 配置页 |
| :---: | :---: |
| ![工作页界面](assets/gui-work.png) | ![配置页界面](assets/gui-config.png) |

## 主要能力

- **本地 OCR**：NDLOCR-Lite 检测/版面/读序 + 48px 行识别，不调用收费 OCR API。一个共享 OCR 进程只加载一套模型和显存缓存；`ocr.lanes`（默认 `1`，允许 `1–2`）控制页面流水线深度。`lane=2` 让一页的检测/预处理与另一页的 48px 识别重叠，本机实测 OCR 阶段缩短约 **14%**。GPU OCR 推荐至少 4 GB 显存，`lane=2` 要求至少 6 GB 显存。
- **自动术语表**：解析完成之后、翻译开始之前，仅根据解析正文与日文/中文维基百科生成术语表；手工术语表始终优先。
- **DeepSeek 翻译**：只使用 DeepSeek 官方 API，模型为 `deepseek-flash`（默认）或 `deepseek-v4-pro`；逐块校验、定向修正，并缓存已译分块。
- **书内并发**：主翻译分块与段落合并批次各自有界并发（默认各 64，可设 1–256）。
- **总最大并发**：所有书本、所有 API 阶段共享一个总请求上限，默认 256；flash 最高 2000，pro 最高 400，且必须严格大于翻译并发数和合并并发数。
- **多书接续（默认开启，无开关）**：一本书完成 OCR 与文本清理后，下一本即可开始 OCR，前一本书继续术语表、翻译、合并和导出；同一时刻仍只有一本书在 OCR/整理。
- **可选段落合并**：只决定相邻短段的自然段分组，不改写译文；默认关闭。
- **断点续跑**：OCR 按页缓存，译文按分块指纹缓存；支持仅解析、复用 OCR、仅翻译、仅导出。
- **可读的进度与日志**：界面显示任务状态、OCR / 翻译 / 合并三条阶段进度条与精简日志；选中文件夹时阶段进度条只显示该文件夹的进度，未选中时跟随最近更新的任务。队列表格仍显示各任务总进度百分比。逐页/逐批明细保存在本机详细日志中，供排障使用。

当前不包含：分章/章节切分、分阶段/按模型的独立并发配额、翻译与合并阶段重叠、Word/EPUB 导出、在线账号或远程服务。单本书内部的 OCR、自动术语表、翻译、段落合并这些阶段仍依次串行。

## 快速开始

### 环境要求

- Windows（当前主要开发与验证环境）；Linux/macOS 未经同等验证。需要 Python 3.12。
- 独立安装的 [Godot 4.7.2](https://godotengine.org/)（仅桌面界面需要）。
- 本地 OCR 使用独立环境，不装进主 Python 环境；首次准备需要联网下载固定版本权重与源码，之后可离线使用。

安装主环境并准备 OCR：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_env.ps1
conda activate novel-translator
python scripts\install_ndlocr48.py --device auto
```

`scripts\setup_env.ps1` 会创建或更新最小的 `novel-translator` Conda 环境；可用 `-CheckOnly` 检查。`install_ndlocr48.py` 会创建项目内的 `.cache/ndlocr48-venv` 并准备检测模型、48px 权重与固定上游源码。

### 桌面界面

1. 双击 [`run_gui.bat`](run_gui.bat)。它用 Godot 4.7.2 打开 `godot_gui/`，前端会自动拉起本地 Python 后端（`127.0.0.1:8765`）。如果找不到 Python，可设置环境变量 `NOVEL_TRANSLATOR_PYTHON`；如果 Godot 不在默认位置，可设置 `GODOT_EXE` 或 `GODOT_CONSOLE_EXE`。
2. 打开“配置”页，查看 OCR 环境/模型状态；缺失时可点“准备 OCR 环境与模型”。
3. 打开“配置”页，填写 DeepSeek API Key 并保存（也可以使用环境变量 `DEEPSEEK_API_KEY`）。点“测试连接”只发送最小请求，不启动作业。
4. 在“工作”页拖入整本扫描图文件夹，或点“添加文件夹…”。每个文件夹的第一层应直接包含扫描图。
5. 选择运行选项后点“开始”或“全部开始”。多书接续默认开启，无需开关：一本书完成 OCR 与文本清理后，下一本自动开始 OCR，前一本继续后续流程。日志区上方只显示 OCR、翻译、合并三条阶段进度条（准备、整理、术语表、导出阶段不显示进度条）；选中某个文件夹时显示该文件夹的进度，未选中时跟随最近更新的任务，其他文件夹的更新不会让进度条跳动。队列表格按书显示各自状态与任务总进度。日志区只显示阶段、真正的警告/错误和结果。

“配置”页管理 API、文件名过滤词库、OCR 流水线 lane 数与环境准备、翻译和段落合并；标签和输入框/选择框保持同一行，字段按内容最小宽度放入弹性 12 栏网格，随窗口宽度和界面缩放按需扩栏或换行，并尽量保持行分布均衡。API Key 输入框与“保存密钥/清除已保存密钥”同一行紧邻排列，OCR 的“刷新环境信息/准备 OCR 环境与模型”同样同一行紧邻左对齐。API 供应商的标准接口地址自动提供，不需要手动填写；修改尚未保存时，底部固定区域左侧会显示“有未保存的修改”，右侧“恢复默认设置/保存配置”紧邻右对齐。“关于”页只读展示项目、流程与后端环境信息；OCR 的阈值类字段与“严格质量检查”请通过配置文件或 CLI 设置，当前界面不提供这些开关。

侧栏“界面缩放”上方的“恢复窗口大小”按钮会把窗口恢复到项目默认大小（1600×1200）；若当前已最大化，会先恢复为普通窗口，并遵守当前界面缩放下的最小窗口尺寸。

### 命令行

只解析，不调用翻译/术语表/搜索 API（示例文件夹不含真实作品内容）：

```powershell
python main.py -i examples\sample_book -o examples\output --parse-only
```

正式翻译（需要 API Key）：

```powershell
$env:DEEPSEEK_API_KEY = "sk-..."
python main.py -i examples\sample_book -o examples\output --ocr-lanes 2
```

复用已有结果：

```powershell
python main.py -i examples\sample_book -o examples\output --translate-only
python main.py -i examples\sample_book -o examples\output --export-only
```

常用参数：

```text
--parse-only             只解析，不调用翻译/术语表/搜索 API
--force-ocr              忽略 OCR 缓存重新识别
--reuse-ocr              只复用兼容且齐全的 OCR 缓存，不加载 OCR 引擎
--translate-only         复用 OCR，重新生成术语表（若开启）并翻译导出
--export-only            只从已有 OCR 与机器译文快照重新导出
--ocr-lanes N            OCR 页面流水线 lane 数（1–2，默认 1；共享一个模型进程，2 实测可缩短 OCR 约 14%）
--translation-concurrency N  主翻译同时进行的请求数（1–256，默认 64）
--max-concurrency N      所有书本、所有 API 阶段的总请求上限（默认 256；flash ≤2000，pro ≤400；必须大于单书翻译/合并并发）
--merge-paragraphs / --no-merge-paragraphs  本次开启/关闭段落合并
--merge-concurrency N    合并同时进行的批次数（1–256，默认 64）
--reasoning-mode MODE    off / low / high / max（默认 max）
--strict                 开启严格 OCR 质量检查
--no-auto-glossary       本次跳过自动术语表
--model deepseek-flash|deepseek-v4-pro
--config config.json     指定配置文件
```

退出码：`0` 成功，`1` 一般错误/缺少 API Key/连接失败，`2` OCR 严格质量检查未通过，`130` 被中断。完整参数、默认值和行为见 [`DEVELOPMENT.md`](DEVELOPMENT.md) 或 `python main.py --help`。

## 常用设置

### DeepSeek 与 API Key

- 只使用 DeepSeek：`api.provider` 固定为 `deepseek`，`api.protocol` 固定为 `openai_chat`，`api.base_url` 标准值为 `https://api.deepseek.com`。
- 模型只有 `deepseek-flash`（默认）和 `deepseek-v4-pro`。思考档位 `api.reasoning_mode` 可选 `off/low/high/max`（默认 `max`），主翻译与自动术语表共用；开启思考时不发送温度参数。
- GUI 保存的 Key 用 Windows DPAPI 加密后写入配置；CLI 优先读 `DEEPSEEK_API_KEY` 环境变量，`.env` 也可提供。Key 不会写入日志、报告或 Markdown。
- 页面上的“测试连接”和“获取模型”都会访问 DeepSeek API；“测试连接”会产生极少量 token 费用。

### OCR lane 与显存

- `ocr.lanes` 控制一次解析任务中**允许同时在途的 OCR 页面数**，默认 `1`，允许 `1–2`。无论 lane 是多少，都只启动 **1 个 OCR 进程、1 套检测器和 48px 模型、1 份 CUDA 缓存**。
- `lane=1` 逐页串行；`lane=2` 时，一页正在 GPU 上做 48px 识别，另一页可以同时做 CPU 检测/预处理，因此通常能缩短 OCR 阶段，但识别模型本身仍然串行。CLI 使用 `--ocr-lanes 2`，GUI 在“OCR 流水线 lane 数”中设置。
- **显存要求**：GPU OCR 推荐至少 **4 GB** 显存；`lane=2` 要求至少 **6 GB** 显存。这里的数值指整张卡的可用显存，并应为 Windows 桌面、远程桌面（例如 Todesk 约 0.4 GB）和其他 GPU 程序留出余量；本机整本峰值已达 4.2 GB，4 GB 是起步推荐，长书或桌面占用较多时建议 6 GB。GPU 显存不足时请改用 CPU；`lane=2` 余量不足时保持 `lane=1`。
- 本机 RTX 4060 8 GB 实测：同一批 84 页（78 个 OCR 页）`lane=1` 为 184 秒、`lane=2` 为 159 秒（约快 **13.6%**），78/78 页 `ocr_raw` 一致，两组峰值总显存都约 3.8 GB；完整书 199 个 OCR 页的 OCR 阶段为 **6 分 38 秒（398 秒）**、仅解析总耗时约 401 秒，对比历史 K=1 的 7 分 45 秒约快 **14.4%**，199/199 页 OCR 结果一致，峰值总显存 4339 MiB。实际提升取决于书的内容、CPU、GPU 和桌面占用，不代表 2 倍加速。
- **CPU 模式下建议保持 `lane=1`**：检测和识别都使用 CPU，`lane=2` 可能因线程争用而没有明显收益。
- 同书页级流水不改变页序：结果仍按页号写入同一份 manifest，完成先后不会改变导出顺序。
- **不要**同时启动多个独立程序实例写同一个输出目录；它们会重复识别并互相覆盖状态文件。GUI 多开窗口也共享同一个后端队列和这套接续调度。
- 本版本不改动 48px 的检测/识别参数、读序、缓存格式和 OCR 签名；从 2.3.0 升级时，旧的 `ocr.concurrency` 会先备份配置，再自动迁移为 `ocr.lanes`（旧值 1/2 保持不变，3/4 合并为 2）。

### 总最大并发

- `api.max_concurrency` 是**所有书本、所有 API 阶段合计**的同时在途请求上限，默认 **256**。翻译、段落合并、自动术语表/Search 共享这一个总池；OCR 页面并发由另一个设置 `ocr.lanes` 单独控制。
- 上限取决于当前主模型：`deepseek-flash` 最大 **2000**，`deepseek-v4-pro` 最大 **400**。在 GUI“配置 → API 设置 → 总最大并发数”或 CLI `--max-concurrency N` 中设置；切换模型时 GUI 会把超出新上限的数值降到新上限。
- 总最大并发必须**严格大于** `translation.concurrency` 和 `paragraph_merge.concurrency`（单书默认各 64）。例如把翻译并发设为 256 时，总并发至少应为 257。GUI、CLI、后端保存和配置文件读取都会校验；不满足时会给出明确错误，不会静默放行。
- 上限按主模型 `api.model` 计算；段落合并使用第二模型时，仍与主翻译共用这个总池。
- 每本书仍使用自己的翻译/合并并发；后台的共享并发协调器让多个书的 worker 共用这个上限，不会因为多开几本就成倍突破。多书接续时多个下游流程可以同时在跑，但实际在途 API 请求数不会超过总最大并发。

### 多书接续

- GUI 多文件夹队列默认开启，无需配置或开关；CLI 仍一次只处理一个文件夹。
- 触发点是一本书完成 OCR、质量检查、文本清理与段落重建并写出解析文档之后。此时下一本开始 OCR，与前一本书的自动术语表、翻译、段落合并和导出重叠；同一时刻只有一本书处于 OCR/文本整理，因此不会同时启动两套 OCR 模型。
- 队列按顺序接续。若前一本仍在后续流程而后一本也整理完成，再下一本会继续开始 OCR；多个后续流程及其单书翻译/合并并发可能重叠。所有在途 API 请求受上面的“总最大并发”约束；遇到限流或明显变慢时，可降低总并发或单书并发。
- 多书同时运行时，每个文件夹的阶段进度分别保存在界面中；点击某一行即可查看该文件夹的 OCR / 翻译 / 合并进度，切换选中行不会丢失其他文件夹的进度。重新开始某本会重置它的进度；取消或失败会清空该本的阶段进度。
- 某本在 OCR/整理阶段失败或被取消时，后端会释放 OCR 槽位让下一本继续；已经接续的其他书不受影响。停止只结束对应书的处理进程，不会停止其他书。

### 自动术语表

默认开启。解析完成后，程序会把解析后的日文正文交给模型挑选候选，再通过 DeepSeek Search API 检索**仅限日文维基百科与中文维基百科**的内容，生成 `work/generated_glossary.json` 和证据报告。手工配置的术语表优先级更高。关闭方式：配置 `glossary_generation.enabled=false` 或 CLI `--no-auto-glossary`。

### 翻译、上下文与段落合并

- `translation.max_source_chars`（默认 9000）和 `translation.max_blocks`（默认 200）决定分块大小。
- `translation.context_paragraphs`（默认 100，范围 0–500）：翻译每块时提供前后各最多 N 个完整原文段落作为只读语境。
- `translation.concurrency` 默认 64，允许 1–256；发生 429、排队或明显变慢时建议调低。
- `paragraph_merge.enabled` 默认 `false`。开启后仅对连续正文块决定分组，不改写译文；`paragraph_merge.reasoning_mode` 默认 `high`，`batch_blocks` 默认 60，`concurrency` 默认 64。
- 可用 `translation.style_notes_path`（GUI“翻译说明/语气表”）附加人工核实的人物资料/用语表；模板见 [`examples/character-notes.template.md`](examples/character-notes.template.md)。程序不会自动填写性别或人物资料。
- 可选手工术语表格式与 `extract_glossary` 待审候选流程见 [`DEVELOPMENT.md`](DEVELOPMENT.md)。

配置文件默认是项目根目录的 `config.json`，完整字段与默认值见 [`assets/config.example.json`](assets/config.example.json) 和 [`DEVELOPMENT.md`](DEVELOPMENT.md)。配置带 `schema_version`；损坏的配置会先备份，不会静默覆盖。

## 输出与日志

输出示例（`mybook` 输入）：

```text
mybook_output/
├─ mybook_zh.md                    简体中文 Markdown（含插图）
├─ mybook_jp.md                    日文原文 Markdown（含插图）
├─ mybook_assets/                  封面/插图资源
└─ work/
   ├─ manifest.json                页面分类、缓存指纹、OCR 指标与复核状态
   ├─ document.json                文本块与图片块结构
   ├─ translation_cache.sqlite3    译文分块缓存
   ├─ translation_units.jsonl      机器译文快照（供仅导出复用）
   ├─ ocr_raw/                     逐页 OCR 行缓存（坐标、置信度、文字、读序）
   ├─ ocr_text/                    逐页清理后的文本
   ├─ logs/
   │  ├─ run.log                   给用户看的精简日志
   │  ├─ run_detail.log            本机完整明细日志
   │  ├─ run_<时间戳>.log          历史精简日志（按 runtime.log_keep 保留）
   │  └─ run_detail_<时间戳>.log   历史明细日志（按 runtime.log_keep 保留）
   └─ reports/
      ├─ run_summary.json          本次运行汇总
      ├─ ocr_quality.md            OCR 质量与行级提示
      ├─ ocr_retry.csv             需要人工确认的质量页
      ├─ failed_pages.csv          失败页明细
      ├─ translation_audit.csv/.md 翻译校验报告
      ├─ glossary_generation.md    自动术语表证据报告（启用时）
      ├─ paragraph_merge.json      段落合并摘要（启用时）
      └─ ruby_candidates.csv 等    其他 OCR 辅助报告
```

### 日志怎么分工

- **`run.log` / 界面日志**：运行头、阶段开始与结束、聚合数量、真正的 WARN/ERROR、最终产物和报告位置。术语表生成会写出四个子阶段的开始提示（提取候选、维基百科检索、生成终稿、终审），因为该阶段耗时较长；逐页 OCR、逐批合并、逐块翻译等例行明细不会刷进这里。
- **`run_detail.log`**：同一次运行的完整记录，包含每页/每批明细、术语表修订来源、OCR 校正和完整路径等，适合本机排障。
- GUI 和 CLI 的实时日志只接收用户需要看到的信息；GUI 用日志级别着色，并在日志区上方用 OCR / 翻译 / 合并三条进度条显示对应阶段进度；队列表格的“进度”列保留任务总进度百分比不变。
- 分享日志前请先脱敏：默认日志已避免作品术语和完整用户路径，但 `run_detail.log`、质量报告和译文中仍可能含有作品相关文本或候选名称。

“严格质量检查”不是 GUI 开关：CLI 使用 `--strict`，或把配置中的 `ocr.strict_gate` 设为 `true`。出现 `blocking_review` 时，可在 `work/reports/ocr_retry.csv` 中把对应行的 `decision` 改为 `accept` 后重跑。`short_page` 与行级提示不会阻断流程。

## 已知限制

- **OCR 仍有残留错误**：个别空格、箭头、弯引号、章节扉页装饰、星号分隔/破折号可能误识；低置信度不代表一定错，程序不会自动删除低分行或自动重识别。当前 48px 模型的硬编码参数不应在未做 gold 回归时修改。
- **每页只读取第一层图片**：不会递归子目录。文件名过滤词库可按名称排除封面/插图/目录/版权/空白页；没有词条命中时按 OCR 结果分类，插图判断是启发式的。
- **严格的 DeepSeek 边界**：没有其他翻译供应商；没有每请求限流或多 Key 轮换。并发额度由账号允许，但更高的在途请求数不等于更快的单请求。
- **总并发是所有下游共用的上限**：同一时刻只有一本书在 OCR/整理，但前几本的后续流程可重叠。总最大并发不会超过当前模型/配置允许的上限，也不会把总并发按模型或按阶段再拆成独立额度。
- **自动术语表每次重新生成**：上一次的 `generated_glossary.json` 会被覆盖；Search 与生成调用会产生费用，专名译名可能跨运行漂移；手工术语表更稳定。
- **段落合并只分组**：不会润色或改写译文；失败批次会回退保留原段落并告警。`--export-only` 只回放已有布局。
- **分发仍是源码运行方式**：本项目暂未提供包含解释器、Godot 与全部模型的离线安装包；新机器仍需安装依赖并运行一次 OCR 准备流程。Linux/macOS 未经同等验证。
- **本地单用户服务**：后端只监听 `127.0.0.1:8765`，使用每次运行令牌认证；没有远程访问或账号体系。
- **校对稿功能已移除**：`work/translation_units.jsonl` 只是机器译文快照，不支持人工译文导入或校对稿流程。

更多排障定位：

- 缺少 API Key：GUI“配置”页保存，或 CLI 设置 `DEEPSEEK_API_KEY`；只解析不需要 Key。
- OCR 环境缺失：运行 `python scripts\install_ndlocr48.py --device auto`，或“配置”页点“准备 OCR 环境与模型”。
- 失败页：查看 `work/reports/failed_pages.csv`；“失败页跳过并继续”只跳过 OCR 单页错误，不跳过翻译 API 错误。下一次正常运行会再次尝试可重试的 OCR 失败页。
- OCR `lane=2` 导致变慢/OOM：把 `ocr.lanes` 调回 `1`，并确认 GPU 显存满足至少 4 GB（lane=2 至少 6 GB）；仍有问题查看 `run_detail.log` 与 `work/reports/ocr_quality.md`。
- 翻译/合并异常或截断：查看 `run.log`、`work/reports/translation_audit.*` 与 `work/reports/paragraph_merge.json`；失败批会在报告中列出。

## 版权与使用责任声明

本项目仅提供本地 OCR、文本整理与机器翻译工具，不在仓库中提供、分发、托管或传播任何书籍、扫描图片或译文内容。使用者必须自行确认并保证：自己合法拥有输入材料及生成结果的全部权利，或已取得权利人充分、有效的授权，对相关文本、图片及输出结果享有**完整、独立的支配权**，并确保输入内容、输出内容及数据来源具备合法授权。

严禁将本项目用于任何违法违规用途，包括但不限于盗版传播、未授权批量抓取与搬运、绕过平台限制、诈骗、诽谤以及其他侵害他人合法权益的行为。使用本项目产生的一切行为与后果（包括内容处理、发布、传播、二次分发、商业化使用等）均由使用者独立承担。项目依赖的第三方模型、API、数据与库（包括 OCR、翻译等）的可用性、准确性、稳定性、费用、风控与合规要求由对应服务方负责；因使用或无法使用本项目造成的直接或间接损失，在法律允许的最大范围内，项目作者、贡献者、维护者及分发者不承担责任。团队或组织使用时应自行完成权限管理、日志审计、内容审核、合规评估并建立人工复核流程。

完整条款（包括使用者权利保证、风险责任、GPL 软件许可与文本权利边界）见 [`COPYRIGHT.md`](COPYRIGHT.md)。不同意该声明请勿使用本项目。

## 许可证与致谢

本项目按 **GPL-3.0-or-later** 发布，许可证全文见 [`LICENSE`](LICENSE)；使用前请阅读 [`COPYRIGHT.md`](COPYRIGHT.md)；变更记录见 [`CHANGELOG.md`](CHANGELOG.md)。直接依赖、模型、Godot 模板及参考项目的许可说明见根 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) 与 [`godot_gui/THIRD_PARTY_NOTICES.md`](godot_gui/THIRD_PARTY_NOTICES.md)。

主要第三方组件：

- [NDLOCR-Lite](https://github.com/ndl-lab/ndlocr-lite)：日文书籍 OCR 模型与检测/版面/读序实现（CC BY 4.0；布局模型另见 DINOv3 许可），本项目以独立环境和子进程调用。
- [manga-image-translator](https://github.com/zyddnys/manga-image-translator)：48px OCR 模型与网络定义（代码 GPL-3.0，权重 Modified MIT），本项目在独立缓存中下载固定版本并调用。
- DeepSeek API：翻译与术语表检索服务。
- **Godot4GUI / DeepScribe**：作者自己的 Godot 4 桌面应用模板与前端/后端项目；本项目沿用其界面与控制库架构并二次开发。
- PaddleOCR / PaddleX：历史对照来源，相关依赖和旧后端已在 2.0.0 移除。

## 开发与测试

面向开发者的实现细节、完整配置参考、全部 CLI 参数、OCR lane 与共享模型设计、提示词/审计、Godot 协议、测试与发布检查见 [`DEVELOPMENT.md`](DEVELOPMENT.md)。

```powershell
conda activate novel-translator
python -m unittest discover -s tests -p "test_*.py" -v
python scripts/check_release.py
```

测试全部离线运行，不访问外部网络、不调用真实 DeepSeek/OCR API、不加载真实 GPU 模型或真实配置。
