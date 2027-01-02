# 开发文档（Japanese Novel Translator）

本文承接实现细节、完整配置与 CLI 参考。面向新用户的介绍、安装步骤、输出与排障见 [`README.md`](README.md)。

## 1. 架构概览

- **桌面界面**：Godot 4.7 工程 `godot_gui/`。入口场景 `scenes/app.tscn`，页面在 `scripts/pages/`，主题与控件在 `scripts/theme/`、`scripts/ui/`。
- **本地后端**：`godot_gui/backend/main.py`，通过本机 WebSocket（默认 `127.0.0.1:8765`）接收前端命令，持有配置与 DPAPI 密钥，按 OCR 整理完成接续队列，并为每个文件夹启动一个 `novel_translator.godot_worker` 子进程。
- **核心流水线**：`novel_translator/pipeline.py` 的 `run_pipeline()`，依次执行图片扫描、OCR、质量检查、文本清理与段落重建、自动术语表、翻译、可选段落合并和 Markdown 导出。
- **本地 OCR**：`novel_translator/ndlocr48_engine.py`、`ndlocr48_worker.py`、`ocr48_runtime.py`。检测/版面/读序来自 NDLOCR-Lite，文本行识别来自 48px AR 模型；两者运行在独立的 `.cache/ndlocr48-venv` 中。
- **全局请求并发**：`novel_translator/concurrency.py`。GUI 后端运行本机回环 permit 协调器，每个 worker 的 API 客户端在每次 HTTP 请求前申请一个总并发名额、请求结束或异常时释放；CLI 使用同进程共享的信号量。工作进程退出时连接关闭，自动归还名额。
- **命令行**：`main.py` → `novel_translator/cli.py`。

主环境只保留 httpx、Pillow、python-dotenv、numpy、websockets 等最小依赖；PyTorch、ONNX Runtime、NDLOCR-Lite、48px 权重都在独立 OCR 环境与缓存中。

## 2. 处理流程

```text
输入文件夹（只扫描第一层图片）
  │
  ├─ 1. 图片扫描与页面分类
  │     文件名命中可配置过滤词库优先；第一页默认作为封面；
  │     其余页面在 OCR 后用文字密度、置信度和图像统计分类。
  │
  ├─ 2. 本地 OCR（NDLOCR-Lite 检测 + 48px 识别）
  │     1 个常驻共享 OCR 进程、1 套检测器/48px 模型（ocr.lanes 默认 1、最大 2）；
  │     工作进程内检测线程与识别线程流水，主进程按页派发并唯一写 ocr_raw/manifest/日志；
  │     输出保留每行坐标、置信度与后端原始读序（source_index）。
  │
  ├─ 3. 文本清理与段落重建
  │     移除明确页码与多页重复的短页眉/页脚；过滤低置信 ASCII 噪声；
  │     合并被拆开的标点框；保守校正日文 OCR；按缩进/短列/引号重建段落；
  │     仅在局部几何证据充分时剥离疑似振假名；跨页未结束句子自动合并。
  │
  ├─ 4. 自动术语表生成（解析后、翻译前；可关闭）
  │     本地解析正文 + 仅日文/中文维基百科 → generated_glossary.json + 证据报告。
  │
  ├─ 5. DeepSeek 翻译
  │     正文段落按字符数/块数切分；逐块标记 [BLK:n]；确定性校验后定向修正；
  │     分块按 translation.concurrency 有界并发；逐块写入 SQLite 缓存。
  │
  ├─ 6. 可选段落合并（默认关闭）
  │     仅对连续非标题正文块返回分组；按批次并发；失败批回退原段落。
  │
  └─ 7. Markdown 导出
        同时生成日文与中文 Markdown、插图资源、报告与机器译文快照。
```

单本书内部的阶段仍依次串行。跨书时，同一时刻最多一本书处于 OCR 与文本整理；它完成整理后，下一本可开始 OCR，前一本继续术语表、翻译、合并与导出（GUI 队列默认行为，无开关）。单个任务内的并发仍发生在 OCR 共享模型的页面 lane、翻译分块级和段落合并批次级；CLI 仍一次只处理一个文件夹。

## 3. OCR 子系统

### 3.1 唯二后端与运行环境

产品只支持 `ocr.backend="ndlocr48"`（配置、CLI、GUI、`ocr_signature` 均固定）：

- 检测/版面/读序：NDLOCR-Lite 2.0.0，ONNX Runtime CPU，`deim-261124`。
- 行识别：manga-image-translator 35bb0de 的 48px AR 模型（PyTorch，`auto` 时 CUDA 可用则用 GPU，否则 CPU）。
- 独立环境默认 `.cache/ndlocr48-venv/`，由 `scripts/install_ndlocr48.py` 创建；检测模型缓存位于 `%LOCALAPPDATA%/ndlocr-lite/models/v2`；48px 权重/字典在 `.cache/ocr48-models/`；固定上游源码在 `.cache/ocr48-upstream/`。可用 `NOVEL_TRANSLATOR_OCR48_MODEL_DIR` / `NOVEL_TRANSLATOR_OCR48_UPSTREAM_DIR` 覆盖后两者。

### 3.2 当前硬编码的 48px 推理协议

以下参数属于当前精度协议，不在配置、CLI、GUI 中，也不在 OCR 缓存签名中：

| 参数 | 值 | 说明 |
|---|---:|---|
| 行图输入高度 | 48 px | 模型结构决定，不是可调超参 |
| `chunk_size` | 16 行 | 每批最多 16 个文本行，不是 16 页 |
| `beams_k` | 5 | beam search 宽度；当前 100 行人工 gold 的 0.228% CER 在该值下测得 |
| `max_seq_length` | 255 | 限制单行解码长度 |
| `pad` | 2 px | 从原页按行框外扩 2 px 裁切 |

不要为了并行或提速直接改这些值；如未来开放为配置，必须纳入 OCR 缓存/算法签名并重新做 gold 回归。

### 3.3 单进程共享模型与页面 lane（`ocr.lanes`）

- **配置**：`ocr.lanes`，允许 1–2，默认 `1`。配置页显示在“OCR 设置”中的“OCR 流水线 lane 数”，CLI 用 `--ocr-lanes N`，后端白名单包含该字段。`CONFIG_SCHEMA_VERSION` 为 6；schema 5 → 6 会先备份原文件，再把旧的 `ocr.concurrency` 迁移为 `ocr.lanes`（1/2 保持不变，3/4 收敛为 2，其他值回退 1）并删除旧键。新配置缺字段时取默认 1。
- **结构**：一次解析任务只启动 **1 个** `NDLOCR48OcrEngine`（一个 `ndlocr48_worker.py` 子进程），加载一套检测器、一套 48px 模型、一份 CUDA 上下文和缓存池。worker 内检测线程读取页面并执行 ONNX 检测/版面/读序；有界识别队列把（原图、行框）交给识别线程，识别线程串行调用同一个 48px 模型，回填结果后按请求 ID 发 JSON 响应。
- **lane 语义**：主进程最多启动 `min(ocr.lanes, 待处理页数)` 条 lane 线程，它们并发调用同一个 thread-safe engine。engine 为每个请求分配唯一 ID 和独立响应队列，reader 线程按 ID 分发，所以响应可以乱序；`lane=1` 同时只有一页在途、保持逐页串行，`lane=2` 最多两页在途，让 CPU 检测/预处理与 GPU 48px 识别流水重叠。lane 不是 OCR 进程数，也不会复制模型或 CUDA 缓存。
- **主线程唯一写盘**：lane 返回的页结果仍回主线程，由主线程独占 `evaluate_lines`、原子写 `work/ocr_raw/page_XXXX.json`、更新并保存 manifest、写日志与进度。页顺序仍由 manifest/页内读序决定，完成顺序不会改变导出。
- **初始化与关闭**：engine 只创建一次；初始化失败或取消直接抛出并清理该进程，不再存在多 worker 兄弟清理。engine `close()` 可重复调用；关闭时先发送 `quit`、唤醒所有等待中的 lane，必要时终止子进程。worker 正常关闭会停止检测线程、丢弃尚未开始的排队页面并退出识别线程；取消/超时/崩溃路径由 engine 的 reader-EOF 或超时抛出 `NDLOCR48WorkerError`，所有 in-flight 调用共同解除。
- **页面局部失败**（worker 返回 `ok:false`，如坏图或识别异常）：
  - `continue_on_page_error=False`（CLI 默认）：立即停止派发新页，等待另一条在途 lane 完成并落盘成功页，然后抛出错误；按页号最小失败页报告，fatal 优先。
  - `continue_on_page_error=True`（GUI 默认勾选）：该页 `mark_page_failed` 并写入失败报告、记录 WARN，然后在同一个健康共享 engine 上重启一条 lane，继续剩余页。
- **环境级失败**（`NDLOCR48WorkerError`：worker 退出、响应超时、进程已关闭、无法发送请求）：`engine_fatal=True`，即使继续模式也会停止派发、关闭共享进程并抛错；当前页保持 pending 以便下次重试。普通页面识别失败仍是 `NDLOCR48EngineError`。
- **取消**：`stop_event` 置位后，等待引擎响应的 lane 抛出 `PipelineCancelled`；主线程停止派发、关闭共享 engine、等待 lane 退出；已完成页保留，未完成页保持 pending 且不写 raw。
- **设备与报告**：实际设备只有 `cuda`/`cpu` 之一；`lane>1` 且设备为 CPU 时记录争用可能限制收益的 WARN。`run_summary.json.ocr` 记录 `lanes`（配置值）、`lanes_used`（实际启动的 lane 数）、`workers_used`（实际 OCR 进程数，0 或 1）、`model_sharing=true`、`devices`。
- **显存与性能**：GPU OCR 推荐至少 4 GB 显存；`lane=2` 要求至少 6 GB 显存（应包含桌面/远程桌面和其他 GPU 程序占用）。本机 RTX 4060 8 GB：84 页（78 OCR 页）lane=1 184 秒、lane=2 159 秒（约快 13.6%，两组峰值总显存都约 3.8 GB），78/78 raw 一致；完整书 199 OCR 页 lane=2 的 OCR 阶段 398 秒、总耗时 401 秒、峰值 4339 MiB，对比历史 K=1 的 OCR 465 秒/总 468 秒约快 14.4%，旧 K=2 的 696 秒约快 42.8%，199/199 raw 一致。加速来自隐藏 CPU 检测/预处理，单模型识别仍串行，不能期待 2 倍，也不保证所有机器都是该数值。
- **缓存兼容与技术边界**：共享拓扑只改变调度，不改变每页输入、模型、48px 参数、读序、缓存格式或 `ocr_signature`。不再支持旧的多完整 worker 池；`ocr.lanes` 大于 2 会被归一化到 2。不先拆“1 检测 + N 识别”，不允许 worker 直接写 manifest/raw，不支持多个独立程序实例写同一输出目录。
- **已知限制**：主模型/缓存仍是一套；lane=2 期间检测和识别线程会争用 CPU，通常收益 14%–18% 但仍需按机器验证。显存/内存不足时用 lane=1；不修改 48px 算法或 `beams` 来换并行。

### 3.4 多书接续（GUI 队列）

- **默认行为**：多书接续本身不需要额外配置项、CLI 参数或 GUI 开关，`CONFIG_SCHEMA_VERSION` 保持 6。后端 `JobManager` 只有一个 OCR 槽位；等待中的书留在原队列，只有槽位空闲时才启动下一本。
- **交接点**：`run_pipeline()` 在完成 OCR、质量检查和文本整理、写出 `work/document.json` 后调用 `ocr_organized_callback`；`godot_worker` 将其转成 `@@JNT_EVENT@@ {"kind":"ocr_organized"}` 行。后端收到该事件后释放 OCR 槽位并启动队首下一本；当前 worker 继续术语表、翻译、段落合并与导出。该事件在解析提前失败（例如严格质量门禁）时不会发出。
- **幂等与失败隔离**：每个 `Job` 用 `ocr_handoff_done` 记录一次交接。已交接的前书之后结束不会影响当前 OCR 槽位；未交接就失败、取消或退出时，`_finish_job`/任务收尾会释放槽位，让下一本继续。取消排队中的书会从队列移除，不会在之后启动。
- **可重叠范围**：同一时刻只有一本书在 OCR/文本整理，所以只有一个 OCR 模型进程。多本已交接的书各自是独立 worker 进程，后续流程可同时继续；若前一本仍在翻译而后一本又完成整理，再下一本也会接续 OCR。因此同时存在的后续流程数不超过队列长度。各书的翻译/合并并发设置继续按书生效，但所有书本、翻译、合并与术语表/Search 的 HTTP 请求都受 `api.max_concurrency` 的共享总上限约束（见 §5.2）；parse-only/export-only 任务不计入总池。
- **停止语义**：停止只终止对应书的 worker，不影响其他已接续的书；`stop_all` 先取消排队任务，再终止所有活动任务，避免槽位释放时误启动新书。应用退出时 `shutdown()` 等待全部任务收尾。
- **界面进度归属**：每个文件夹分别保存 OCR / 翻译 / 合并三条进度。工作页选中某一行时只显示该文件夹的进度，其他文件夹的更新不会移动进度条；未选中时跟随最近更新的任务。切换选中行会显示该行此前累计的进度；重新开始、取消或失败会重置该行的阶段进度。
- **边界**：CLI 不提供多书队列；没有 OCR 进程间锁，仍要求一个后端实例独占输出目录。单本书内部的阶段顺序、OCR lane、翻译/合并、缓存和报告格式均未改。

## 4. 日志与进度

### 4.1 `Reporter`

`novel_translator/pipeline.py` 的 `Reporter` 负责写日志、回调与进度：

```python
reporter.log(message, level="INFO", detail=False)
reporter.detail(message, level="INFO")   # 仅 run_detail.log
reporter.warn(message)                    # WARN，默认日志 + GUI + 明细
reporter.error(message)                   # ERROR，默认日志 + GUI + 明细
reporter.progress(phase, current, total, message)
```

- 默认日志 `work/logs/run.log`：只写非 `detail` 且非 `DEBUG` 的条目，格式 `[HH:MM:SS] LEVEL message`。
- 明细日志 `work/logs/run_detail.log`：写全部条目（包括默认日志内容），用于本机完整排障。
- 运行失败时，CLI/worker 会把未捕获异常追加到本次运行的两个日志：默认日志用脱敏文本，明细日志保留完整异常；只有本次运行已创建 `Reporter` 时才追加，避免写进旧日志。
- 两个日志文件各自按 `runtime.log_keep` 轮转：`run_<UTC时间戳>.log` 与 `run_detail_<UTC时间戳>.log`；`keep=0` 不保留历史。
- `log_callback(message, level)` 只接收默认日志；GUI 因此只看到阶段、聚合结果、WARN/ERROR；CLI 在 WARN/ERROR 前加 `[WARN]`/`[ERROR]` 前缀。
- 模块级回调（`TranslationService`、`merge_paragraphs`、`generate_glossary`）使用 `on_log(message, level, detail)`，由 pipeline 直接传 `reporter.log`。`ApiClient.on_log` 保持单参数，pipeline 将其映射为 WARN。
- 默认日志不写作品术语候选/译名修订明细和完整用户路径；运行头 `运行开始：YYYY-MM-DD HH:MM:SS（版本 X.Y.Z）` 写一次完整日期，行内使用 `HH:MM:SS`。阶段行不再重复时间，结束行只写用时。

### 4.2 哪些内容属于明细

- OCR：逐页完成记录（页号、文件名、分类、字符数、置信度、累计完成数）。
- 翻译：每个分块完成记录、缓存命中、一致性检查/定向修正的过程记录；`第 N 个分块完成（累计 M/T）` 不再以完成顺序冒充累计数。
- 段落合并：每批开始/完成（批次号、block 范围、缓存命中或用时）。
- 自动术语表：非维基结果丢弃明细、终审修订的源词/旧译/新译明细（默认日志只留“修改 N 条”）。
- DEBUG 条目只进入明细日志，不发送到 GUI。后端 `JobManager._log` 也会丢弃 DEBUG 级别的广播。

### 4.3 GUI 进度

- 后端把 worker 的 `progress` 事件按阶段换算为任务总进度（`_phase_percent`，列表百分比不变），并在 `job_progress` 中广播 `phase`、`percent`、`phase_percent`、`message`。`phase_percent` 是该阶段 `current/total` 的 0–100，独立于总进度。
- 工作页的“进度”列继续显示总百分比与 tooltip；日志区上方只有 3 条阶段进度条：OCR、翻译、合并。当前阶段使用 `phase_percent`，先前阶段标记为完成，后续阶段置空；准备、整理、术语表、导出阶段不显示进度条。段落合并使用独立的 `merge` 阶段和合并进度条（总进度映射仍保持 94%），不会刷新翻译进度条。
- 三个阶段进度按文件夹独立保存在 `_files[path].stage_state`。选中表格行时（`TreeTable.item_selected`）阶段条只渲染该文件夹的进度；其他文件夹的更新只写各自的 `stage_state`。未选中任何行时跟随最近一次阶段更新；取消选中会回到该视图。切换选中行会显示该行此前累计的进度。
- 任务成功时只把本次实际进入过的长阶段标记完成（例如仅解析时翻译/合并保持“未运行”）；取消/失败会重置该任务的阶段进度，重新排队会重置该任务。连接断开只重置当时仍在进行中的任务，已完成的选中任务保留其最终进度。

## 5. 翻译、提示词与校验

内置系统提示词与用户模板位于版本化 JSON `novel_translator/prompts/ja_zh.json`，由 `prompting.py` 校验加载；`PROMPT_VERSION`、内容 SHA-256、模板来源路径写入报告与缓存指纹。可用 `translation.prompt_path`（`--prompt`）指定自定义 JSON，用 `translation.style_notes_path`（`--style-notes`）附加项目说明/人物资料/语气表。

提示词适用于任意日文轻小说，不写死作品/卷数/角色名；要求自然简体中文、保留 `[BLK:n]` 输出契约、结合命中的术语表和上下文、处理 OCR 错误/引号/称谓，并规定只有原文明示或可靠人工资料支持时才使用“他/她”。

### 5.1 确定性校验

| 校验 | 说明 |
|---|---|
| 块标记 | `[BLK:0]..[BLK:n-1]` 必须完整、顺序正确、无重复/多余块 |
| 空块 | 译文块不能为空 |
| 长度比例 | 译文/源文有效字符数明显过短或过长会失败 |
| 假名残留 | 译文里假名过多会失败 |
| 抄原文 | 检测译文是否复制了源文行 |
| 模型说明 | 检测“以下是翻译”“如需调整”等多余文字 |
| 异常重复 | 保守检测相邻不同原文产生完全相同的译文、连续重复句子/长 n-gram；正常拟声词/短句不误判 |
| 中文占比 | 长译文中汉字占汉字+拉丁字母比例过低会失败 |

基础校验通过后还有一层**逐块一致性修正**：保守检查未落实的术语、别名译名缺失、两个及以上假名残留、原文未出现的五字母以上小写英文词；只重发被标出的段落，修复按块验收，无法消除则保留译文并报告待复核。

### 5.2 并发与缓存

- `translation.concurrency`（默认 64，1–256）控制书内分块并发；调用线程只提交各分块互不重叠的 `block.translated`，报告按原分块顺序重建。
- `api.max_concurrency`（默认 **256**）控制所有书本、所有 API 阶段合计的同时在途 HTTP 请求数：主翻译、段落合并、自动术语表/Search 共用一个总池。上限随主模型变化：`deepseek-flash` 2000，`deepseek-v4-pro` 400；且必须严格大于 `translation.concurrency` 和 `paragraph_merge.concurrency`。`AppConfig.normalize()` 校验并抛出 `ConfigError`，CLI、后端 `config_set`、保存和 GUI 保存前同样检查；GUI 切换模型时把超出新上限的数值压到新上限。OCR 页面并发仍由 `ocr.lanes` 独立控制，不计入 API 总池。
- **共享协调器**：GUI 后端 `serve()` 启动 `ConcurrencyCoordinator`，通过仅本机回环的临时端口与随机令牌向 worker 传递环境变量（不写配置/快照/日志）。每个 `Job` 在入队时冻结 `api.max_concurrency`；`ocr_organized` 时将 API 任务加入总池，多个 API 任务的生效额度取它们快照中的最小值，任务结束时移除。worker 的 `ApiClient` 每次 `_request` 通过一个租约连接申请名额；成功、HTTP 失败、超时或重试等待都会释放，进程被杀也会因连接断开自动归还。协调器不可用时按可重试的 `concurrency` 类 `ApiError` 报错，不会静默绕过。CLI 单进程使用同一上限的本地共享 limiter。
- **边界**：总池的上限按主模型 `api.model` 计算；段落合并使用第二模型时仍与主翻译共用同一个总池和上限。协调器只限制任务 worker 的 API 请求，不限制界面手动“测试连接/获取模型”的单次请求。
- 相同分块指纹的并发请求按指纹串行并共享首个成功/失败结果；多个分块失败时按最小分块索引抛出，其余失败写入日志。
- `TranslationCache` 使用 `check_same_thread=False` 的 SQLite 连接并加锁；`ApiClient` 的计数、usage、重试统计与日志回调加锁。
- 缓存指纹包含源文、命中的术语表、模型、提示词内容与 hash、人物资料 hash、上下文段落数、思考档位等；命中缓存不发起 API 请求。

### 5.3 上下文

`translation.context_paragraphs` 默认 100（0–500）：对每个分块取之前最近 N 个和之后最近 N 个完整原文段落作为只读语境；不取译文、不按字符截断、不带 `[BLK:n]` 标记；遇到标题/插图带分隔标记。上下文内容和段数进入缓存指纹与报告。

## 6. 自动术语表

`glossary_generation.enabled` 默认开启；正常模式和“仅翻译”在解析文档生成后、翻译 API 开始前执行；“仅解析”“仅导出”跳过。

1. **候选提取**：只把 `document.text_blocks()` 的日文正文送给模型；候选的 `source`/`aliases` 最终必须在解析正文中逐字（忽略空白）匹配，否则丢弃。
2. **维基百科检索**：通过 DeepSeek Search API（`need_content=true`）检索，查询词由程序追加 `site:ja.wikipedia.org OR site:zh.wikipedia.org`，结果经过严格主机白名单；当前不调用 Fetch API。结果按 URL 缓存正文，优先每语言一页。
3. **术语表生成**：用本地正文 + 候选 + 检索证据生成终稿，全部 `locked:false`。
4. **一次终审核对**：只对高风险非人名类别（赛事/机构/技艺/道具等）做定向修订，程序保护人名/地名/作品名等条目；失败时回退保留初审术语表并告警。

输出：`work/generated_glossary.json`、`work/reports/glossary_generation.json`、`work/reports/glossary_generation.md`。与手工术语表合并时，系列/本书术语表优先，自动条目只在所有 source/aliases 不冲突时追加。

术语表生成目前是一个串行阶段（候选提取 → 逐候选检索 → 终稿生成 → 终审）；它是真实整本流程中耗时占比较高的阶段，提速方案见本地内部调研文档，不在本文档展开。

## 7. 段落合并

- `paragraph_merge.enabled` 默认 `false`；`batch_blocks` 默认 60，`concurrency` 默认 64（1–256）。
- 仅把非标题连续正文块送模型，输入是已翻译文本与原始 `block_id`；标题与插图是硬边界。
- 模型只能返回 `{"groups":[[编号,...],...]}`；程序严格校验 JSON、全覆盖、无重复/遗漏、顺序正确、组内连续；格式不对重试一次，仍失败则该批回退原段落并告警。
- 每批开头是上一批最后一块（锚点），整批仍最多 `batch_blocks` 个编号；摘要/报告记录 `overlap_joins`。
- 输出上限沿用 `api.max_output_tokens`（默认 65536；思考 token 计入上限）。单批截断只回退该批并继续后续批次；鉴权/额度/模型/请求错误立即停止；其他连续普通失败按原批次顺序的前缀判断，连续 2 批早停。
- 并发下按原批次索引拼接结果；缓存写入在主线程落盘；失败批不缓存。
- 布局保存到 `work/paragraph_layout.json` 与 `work/paragraph_layout_cache.json`；`--export-only` 只回放已有布局，不调用 API。

## 8. 配置参考

默认配置是项目根目录的 `config.json`（`NOVEL_TRANSLATOR_DATA_DIR` 可改变默认数据目录；CLI `--config` 或 `NOVEL_TRANSLATOR_CONFIG` 可指定路径）。示例文件 [`assets/config.example.json`](assets/config.example.json)：

```json
{
  "schema_version": 6,
  "api": {
    "provider": "deepseek",
    "protocol": "openai_chat",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-flash",
    "temperature": 0.35,
    "max_output_tokens": 65536,
    "max_concurrency": 256,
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
    "lanes": 1,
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
  "runtime": {"last_input_dir": "", "last_output_dir": "", "log_keep": 20}
}
```

说明：

- `api_key_encrypted` / `api.api_keys_encrypted` 由 GUI 用 DPAPI 写入，不是人工填写字段；不要手动把明文 Key 写进 JSON。
- `api.provider`/`api.protocol` 恒为 `deepseek`/`openai_chat`；`api.model` 仅 `deepseek-flash` / `deepseek-v4-pro`；`api.reasoning_mode` 为 `off/low/high/max`（默认 `max`），同时控制主翻译与自动术语表；`api.reasoning_budget_tokens` 恒为 0（兼容旧报告字段）。`api.max_concurrency` 默认 256，flash 最大 2000、pro 最大 400，且必须严格大于翻译/合并并发；不满足时加载/保存返回 `ConfigError`（加载失败会先备份配置）。
- `ocr` 只保留 `backend`（固定 `ndlocr48`）、`ndlocr48_python`、`ndlocr48_device`、`lanes`（1–2，默认 1）与质量/报告字段 `confidence_threshold` / `text_ratio_threshold` / `min_reference_chars` / `strip_ruby` / `ruby_width_ratio` / `strict_gate`。修改 `strip_ruby`/`ruby_width_ratio` 目前不会刷新已缓存页的质量指标（已知缺陷，默认流程不触发；调整前请先了解这一点或先清空对应 OCR 缓存）。
- `translation.concurrency` 与 `paragraph_merge.concurrency` 允许 1–256；1 为串行。`paragraph_merge.reasoning_mode` 默认 `high`，显式 `off/low/max` 保留。段落合并输出上限沿用 `api.max_output_tokens`。
- `runtime.log_keep` 为每类日志保留的份数（含当前文件；0 不保留历史）。
- DeepSeek 账号并发额度（`deepseek-flash` 2500 / `deepseek-v4-pro` 500，账号级）只是允许同时在途的上限，不等于单请求速率恒定；出现 429/排队/明显变慢应降低应用侧并发。

### 8.1 文件名过滤词库

`filename_hints` 五类按 `cover → illustration → toc → copyright → blank` 顺序匹配，先命中者优先。对去掉扩展名的文件名不区分大小写匹配：词条含 `*`/`?` 时对整个 stem 做通配；不含通配符时英文/数字按整词、日文/中文按子串。修改保存后再次运行只重算 `hint_kind` 改变的页面；分类变化会使 `--reuse-ocr` / `--translate-only` / `--export-only` 明确拒绝，需先正常运行一次。文件名词库可在 GUI 配置页逐类编辑，每类最多 200 条、单条最多 120 字符。

### 8.2 API Key 处理

- GUI 填写的 Key 经 Windows DPAPI 加密保存进 `config.json` 的 `api.api_keys_encrypted["deepseek"]`（仅当前 Windows 用户可解密）；`api.api_key_encrypted` 是旧单 Key 镜像。旧配置首次读取时会迁移旧 Key。
- GUI 任务优先级：已保存的 DeepSeek Key > `DEEPSEEK_API_KEY` 环境变量（后端启动 worker 时通过 `NOVEL_TRANSLATOR_API_KEY` 传入，只在进程环境里）。CLI 优先级相反：环境变量 > 已保存 Key。
- 后端只向前端回传 `has_key` / `key_ok` / `stored_key_states` / `env_key_providers`，不回传密文/明文；日志会对 Key 脱敏。
- 非 Windows 平台不能使用 DPAPI 保存，请使用环境变量。控制通道访问令牌与 API Key 无关：由 Godot 每次运行生成，经受限运行时文件交接，只做 HMAC 证明，不发送原始令牌。

### 8.3 思考模式

| 值 | 请求字段 | 说明 |
|---|---|---|
| `low` | `thinking.enabled` + `reasoning_effort: "low"` | 省略 `temperature` |
| `high` | `thinking: {"type":"enabled"}` + `reasoning_effort: "high"` | 省略 `temperature` |
| `max`（默认） | `thinking.enabled` + `reasoning_effort: "max"` | 省略 `temperature` |
| `off` | `thinking: {"type":"disabled"}` | 非思考；温度才生效 |

旧 `auto` → `off`，`minimal` → `low`，`medium`/`xhigh` → `high`，未知值回退当前默认 `max`。档位进入翻译缓存指纹、报告与 `translation_units.jsonl`。

## 9. CLI 参考

```text
-i/--input DIR             输入文件夹（只接受文件夹）
-o/--output DIR            输出目录（默认：输入同级 <名称>_output）
--config FILE              配置文件
--parse-only               只解析
--force-ocr                忽略 OCR 缓存，重新识别所有页
--continue-on-page-error   OCR 单页失败记录后继续（CLI 默认失败即停）
--reuse-ocr                复用兼容且齐全的 OCR 缓存，不加载 OCR 引擎
--translate-only           复用 OCR 后重新生成术语表（若开启）并翻译导出
--export-only              只从缓存 OCR 与机器译文快照重新导出
--ndlocr48-python PATH     指定 NDLOCR+48px 独立环境的 python.exe
--ndlocr48-device auto|cpu|cuda  48px 识别设备
--ocr-lanes N              OCR 页面流水线 lane 数（1–2，默认 1；共享一个模型进程，2 要求至少 6 GB 显存）
--model deepseek-flash|deepseek-v4-pro
--reasoning-mode off|low|high|max
--translation-concurrency N  主翻译并发（1–256，默认 64）
--max-concurrency N        所有书本/所有 API 阶段总并发（默认 256；flash 最大 2000，pro 最大 400；须大于单书翻译/合并并发）
--strict                   严格 OCR 质量检查
--glossary FILE            本书术语表
--series-glossary FILE     系列术语表（本书覆盖未锁定项）
--extract-glossary         翻译后提取待审候选（默认关闭）
--auto-glossary / --no-auto-glossary  本次开启/关闭自动术语表
--apply-glossary-candidates FILE --glossary TARGET [--candidate-ids IDS]
--prompt FILE              自定义提示词 JSON
--style-notes FILE         翻译说明/人物资料文本
--context-paragraphs N     前后各 N 个完整原文段落（默认 100；0=关闭）
--max-source-chars N       单块最大字符数（默认 9000）
--max-blocks N             单块最大段落数（默认 200）
--merge-paragraphs / --no-merge-paragraphs
--merge-source translation|secondary
--merge-model MODEL        第二模型（使用 secondary 时必须显式给出）
--merge-reasoning-mode off|low|high|max  默认 high
--merge-batch-blocks N     每批最多文本块数（1–200，默认 60；含 1 个锚点）
--merge-concurrency N      合并并发（1–256，默认 64）
--test-connection          测试 API 配置（最小请求）
--list-models              获取可用模型列表
--check-models             只检查本地 OCR 环境/模型（不下载、不启动 OCR）
--prepare-models           创建/修复 OCR 环境并校验模型（可联网）
--json                     与 --test-connection/--list-models 一起输出 JSON
--debug                    异常时打印堆栈
--version                  显示版本
```

退出码：`0` 成功；`1` 一般错误/缺少 API Key/API 连接或模型获取失败；`2` OCR 严格质量检查未通过；`130` 被 Ctrl+C 中断。

阶段重跑：

- `--export-only` 只读 OCR 缓存与机器译文快照，重新导出 Markdown、插图与报告，不调用 OCR/翻译/术语表/分组 API，也不需要 API Key；快照缺失、版本过旧或与当前原文/顺序不一致时明确失败。未生成中文稿时，旧中文稿会改名为 `<stem>_zh.stale.md`。
- `--reuse-ocr` 不加载 OCR 引擎；缓存缺失或不兼容时明确失败，不静默重跑。
- `--translate-only` 在复用 OCR 并重建解析文档后、翻译前按配置重新执行自动术语表；可用 `--no-auto-glossary` 或配置关闭。
- 非翻译导出不会生成中文 Markdown；若已有旧中文稿会改名保留并写入 warning/`run_summary`。

### 9.1 术语表文件格式

旧式纯文本 UTF-8（`原文 → 译名`，支持 `→`、`=>`、`->`、Tab；`#` 注释；`<ruby>...</ruby>` 取 base）仍兼容。推荐版本化 JSON：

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

只注入当前分块命中的 source/alias 条目；`locked` 只影响系列合并与候选批准。系列表先加载，本书表覆盖未锁定项；`locked` 系列条目不可覆盖。`extract_glossary` 默认关闭；候选需显式执行批准命令，不自动改正式术语表。

### 9.2 严格质量检查

- 低置信度页首次识别后直接标 `blocking_review`，不自动重识别；严格模式下在翻译前停止。
- 相对邻页偏短但置信度/合理性正常的正文页标 `short_page`（通常为章节/卷尾边界），不阻断；存在低置信/低合理性/低置信行时才标 `length_review`。
- 行级最低置信、低置信行数、装饰行（如 `＊ ＊`、`──`）只写 `ocr_quality.md` 与 manifest 作为弱提示；带引号的静默台词不算装饰行；不自动删除文字或触发重识别，不生成 `ocr_retry.csv` 行。
- 严格模式会生成 `work/reports/ocr_retry.csv`；人工把对应行 `decision` 改为 `accept` 后重跑即可放行。对应配置为 `ocr.strict_gate`；GUI 不提供该开关。

## 10. Godot UI 与后端协议

- 工作页：拖放/添加文件夹 → TreeTable 队列 → 批量操作与运行选项 → 阶段进度条 + 日志。表格支持整行悬停/选中与行内动作；后端默认按 OCR 整理完成接续：一本书完成 OCR/文本整理后，下一本开始 OCR，前一本继续后续流程。三个阶段进度条按文件夹分别保存，选中某行时显示该文件夹的进度，未选中时跟随最近更新的任务；队列表格按书显示状态和总进度。
- 三页共用 `PageFrame`（`scripts/ui/page_frame.gd`）：16 px 页边距、12 px 滚动条槽、等宽内容列，内容最小宽 784 px（最小窗口 1024×640）；配置页 OCR 环境状态与准备按钮在 OCR 设置卡片内。共享组件包括 `SettingRow`、`FormGrid`、`ActionButton`、`StatusText`、`ActionButtonGrid`：表单字段通过 `FormGrid` 的弹性 12 栏网格排列，**标签与控件同一行**，一个字段（标签+控件）作为整体按最小内容宽度占用栏位；当前栏宽不足时按该字段实际最小宽度增大跨度（6/12→9/12 只是可能结果之一，不是固定规则），仍然放不下才换到下一行。偶数个字段若流式排布只剩一个末尾孤项，会尝试改成更均衡的分组（例如 3+1 → 2+2）。操作按钮仍按可用宽度选 2/3/4/6 个/行，但按钮自身不再被拉伸。`ThemeFactory`/`ThemePalette` 不再包含已删除的 8 个控件类型或图表/色标/伪彩图令牌。
- 配置页：五张卡片（API、文件名过滤词库、OCR、翻译、段落合并），固定底部保存栏。API 供应商/协议共用一行，`api.base_url` 不再显示为手动输入框（标准供应商地址按目录自动提供，保存时仍写入配置）；API Key 输入框、保存密钥、清除已保存密钥在同一行紧邻排列（按钮不占 12 栏网格）；OCR 刷新环境信息/准备 OCR 环境与模型同样在同一行紧邻左对齐、不使用按钮网格；模型、思考强度、获取模型、测试连接在目标宽度下一行，并有窄宽度自动换行；API 六个参数为 4+2 行；翻译数值参数为 单块最大字符 / 单块最大段落 / 上下文段落数 / 翻译并发数 一行；文件名过滤保持原布局；复选框只按图标与文字宽度响应点击。底栏左侧常驻“有未保存的修改/所有修改已保存”状态（含未保存的 API Key 输入），右侧“恢复默认设置/保存配置”按内容宽度紧邻右对齐、不使用 12 栏操作网格。`tests/godot_config_layout_probe.gd` 是离线几何/状态探针（当前 11 个 `FormGrid`、125% 与 150% 缩放、最小窗口、标签/控件同行、字段按需扩栏/换行、偶数项末尾孤项均衡、Key/OCR 按钮紧邻排列、右对齐底栏、脏状态、复选框可点击宽度）。关于页只读展示项目、流程、后端环境与 OCR 版本/校验状态，不提供按钮；环境探测在可见时异步刷新。`tests/godot_gui_pages_probe.gd` 覆盖三页等宽、按钮网格（含 2/3/4/6 档）和 OCR 环境状态。修改布局后应重跑 `tests.test_godot_ui`。
- 侧栏底部“界面缩放”上方提供“恢复窗口大小”按钮；`AppShell.get_default_window_size()` 取项目设置的默认 1600×1200 并受当前 `Window.min_size` 限制，`AppShell.restore_window_size()` 解除最大化/全屏、恢复尺寸并写入 `user://config.cfg`。`tests/godot_gui_pages_probe.gd` 同时检查按钮文案/位置与点击后窗口恢复。
- 通信：`scripts/autoload/net_client.gd` ↔ `godot_gui/backend/main.py`，JSON 命令与事件。认证使用每次运行生成的 256-bit 令牌：后端发 `auth_challenge`，前端回 nonce 与 HMAC 证明；令牌/nonce/proof 不进入命令行、配置、日志或 URL。后端监听 `127.0.0.1`，`--dev-no-auth` 仅供显式本地调试。
- 后端配置白名单 `_CONFIG_SCHEMA` 包含 `ocr.lanes`；`config_set` 只更新前端提交的字段。API Key 有独立命令并只以密文回传状态。
- 作业：每次 `job_start` 冻结一份不含密文的配置快照；后端为任务启动 `novel_translator.godot_worker`，worker 以 `EVENT_PREFIX` JSON 行输出 log/progress/ocr_organized/error/result 事件。`ocr_organized` 是书间接续信号，不直接广播给前端；其余事件仍按 `path` 归属到对应书本。日志级别由 pipeline 传出的真实 INFO/WARN/ERROR 决定；DEBUG 与明细日志不发送给 GUI。
- `BackendLauncher` 负责探测 Python、自动拉起后端、在最后一个前端退出时收尾；`run_gui.bat` 在缺少 Godot 导入缓存时先自动导入资源。`.godot/` 是 Godot 导入缓存，不能删除。
- 配置带顶层 `schema_version`（当前 6）；损坏 JSON、字段类型错误、未知字段/不支持的版本会先备份为 `config.json.bak.<UTC 时间戳>` 并返回 `ConfigError`/`config_error`，不会静默用默认值覆盖。

## 11. 开发、测试与发布

### 11.1 环境

- 主 Python：Conda 环境 `novel-translator`（Python 3.12）；依赖见 `requirements.txt`、`requirements-dev.txt`、`pyproject.toml`、`uv.lock`。
- Godot 4.7.2 独立安装；测试可用 `GODOT_CONSOLE_EXE`（优先）或 `GODOT_EXE` 指定，或放在 `tools/godot/`。
- OCR 环境由 `scripts/install_ndlocr48.py` 管理；不要将 PyTorch/CUDA/OpenCV 安装进主环境。
- 主程序/测试环境可用官方 Python 3.12 或 Conda 环境；仓库不要求系统级 Python 包。

### 11.2 测试

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
python scripts/check_release.py
uv lock --check
```

- 测试全部离线：使用 `127.0.0.1` 假 HTTP、假 OCR/翻译/术语表客户端；不访问外部网络、不调用真实 DeepSeek/Search/OCR、不加载真实 GPU/OCR 模型、不读取真实 `config.json`。
- 覆盖：配置与 DPAPI、图片扫描与清单缓存、OCR 读序/振假名/质量、共享 OCR engine 的多请求 ID 路由/乱序响应、页面 lane 重叠与 lane=1 串行、OCR 整理完成回调的触发点、多书接续的槽位交接/重复事件/取消排队/失败释放、全局总并发的本地 limiter/回环协调器/等待释放与取消/API 客户端租约、flash/pro 上限与“严格大于单书并发”的配置/CLI/后端校验、失败/取消/致命错误/续跑边界、文本清理与段落重建、提示词与确定性审计、自动术语表、DeepSeek 请求与重试、翻译分块/合并批次并发与缓存线程安全、日志分层/级别/敏感明细隔离、阶段复用与故障隔离、Godot UI 契约与无头冒烟、WebSocket 后端协议等。
- 无 OpenCV 的主环境会按设计跳过 1 项 48px 裁切测试。当前测试数量会在每次发版时同步到 CHANGELOG；以实际运行结果为准。
- 本地只保留测试，不要求 GitHub Actions workflow。

### 11.3 项目结构

```text
Japanese-novel-translator/
├─ main.py                    CLI 入口
├─ run_gui.bat / run_cli.bat  启动脚本
├─ version                    共享版本号
├─ pyproject.toml / uv.lock   依赖元数据与锁文件
├─ LICENSE / COPYRIGHT.md / THIRD_PARTY_NOTICES.md / CHANGELOG.md
├─ README.md / DEVELOPMENT.md
├─ godot_gui/                 Godot 4.7 工程、页面、主题、WebSocket 后端
├─ novel_translator/          OCR → 清理 → 术语表 → 翻译 → 合并 → 导出、配置、审计与报告
├─ scripts/
│  ├─ setup_env.ps1           创建/更新 Conda 环境
│  ├─ install_ndlocr48.py     安装独立 OCR 环境与固定权重/源码
│  ├─ check_release.py        只读发布检查
│  └─ translation_benchmark.py 离线回归评测入口
├─ assets/                    图标、配置示例
├─ examples/                  合成示例图片、人物资料模板、评测基准示例
├─ requirements.txt / requirements-dev.txt
└─ tests/                     单元测试、Godot 与后端协议测试
```

`tools/godot/` 如存在，用于存放本地 Godot 可执行文件，不随仓库提交。

### 11.4 发布检查

`scripts/check_release.py` 只读检查必需文件（含本文件）、版本号/CHANGELOG 当前版本、许可证与 GPL 声明、公开源码/脚本中的本机路径标记、示例配置无 Key，并可运行 `uv lock --check`；它不校验配置 schema、README 内容或提示词引用。发布前请同时运行 `compileall`、ruff 未使用导入/变量检查、`git diff --check` 与完整离线测试。版本号只改根 `version` 文件，`pyproject.toml` 动态读取。

### 11.5 开发约束

- 不提交 `.cache/`、`experiments/`、真实 `config.json*`、`*_output/`、`.godot/`、模型权重或私有小说数据；仓库的 `.gitignore` 已覆盖这些本地资料。公开文档不要引用本地私有笔记。
- 不调用真实 DeepSeek/OCR API 作为自动化测试的一部分；真实运行请使用新输出目录，不覆盖既有输出，不把 Key 写入日志/报告/缓存/错误/快照。
- 修改 OCR 读序、振假名、质量规则、48px 参数或提示词时，应同步检查缓存指纹与签名；参数改动需要 gold 回归。
- 修改配置字段时同步：`config.py`、`assets/config.example.json`、CLI、Godot 配置页与后端白名单、契约/几何测试、README/DEVELOPMENT/CHANGELOG。
- 修改日志/事件协议时同步：`Reporter`、CLI、`godot_worker.py`、`godot_gui/backend/main.py`、`work_page.gd` 及相关测试。
- 许可证边界：参考项目 `manga-translator-ui` 为 GPL-3.0，只借鉴思路，不复制代码；不得重新引入已移除的后端/供应商或校对稿功能，除非有明确的新设计和授权。

## 12. 第三方与许可证

- [NDLOCR-Lite](https://github.com/ndl-lab/ndlocr-lite)：CC BY 4.0；布局模型另见 DINOv3 许可。本项目以独立环境和子进程调用，未复制其代码或权重进仓库。
- [manga-image-translator](https://github.com/zyddnys/manga-image-translator)：48px OCR 模型与网络定义（代码 GPL-3.0，权重 Modified MIT），在独立缓存中下载固定版本并调用。
- DeepSeek API：翻译与检索服务，受服务方条款约束。
- **Godot4GUI / DeepScribe**：作者自己的 Godot 4 桌面应用模板与前端/后端项目，MIT 架构来源；本项目沿用并二次开发。
- 更完整的许可与历史披露见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)、[`godot_gui/THIRD_PARTY_NOTICES.md`](godot_gui/THIRD_PARTY_NOTICES.md) 与 [`LICENSE`](LICENSE)。
