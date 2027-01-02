# Changelog

All notable changes to Japanese Novel Translator are recorded here. The root
[`version`](version) file remains the single version source.

## Unreleased — 2027-01-02

- **Equal-width page frame and compact responsive config form grid.** Work,
  Config and About now share `PageFrame`: 16 px page margins, a reserved
  12 px scrollbar gutter and one equal-width content column. The minimum
  content width is 784 px at the 1024×640 minimum window. Config fields now
  use a shared `FormGrid` (12 columns with labels inline beside their
  controls). Each field has a requested span and expands it by the amount its
  label+control minimum width actually needs (6/12 → 9/12 is only an example,
  not a fixed rule), wrapping only when the expanded span no longer fits.
  When an even set of fields would otherwise leave one orphan in the last
  row, the grid tries a more balanced grouping (for example 3+1 → 2+2).
  Input boxes, selects, number fields and buttons take their content/minimum
  width instead of stretching across the page. The action
  grid still switches between 2, 3, 4 and 6 buttons per row as width changes,
  with each compact button starting on its 12-column left edge; the footer
  keeps a fixed status/action area. API provider and protocol share one row;
  the manual API address field is removed (standard provider URLs come from
  the catalog automatically); save/clear key sit directly below the API Key
  input; model, thinking strength, fetch models and test connection share one
  row; the six API parameters use 4 + 2 (retry) rows; translation numeric
  options are ordered 单块最大字符 / 单块最大段落 / 上下文段落数 / 翻译并发数 on
  one row. Filename filter keeps its existing layout, and checkboxes no
  longer expand their clickable area across the row.
- **Unsaved-changes indicator.** The fixed footer now persistently shows
  “有未保存的修改” or “所有修改已保存” (or that the configuration has not been
  read yet). It updates for every text field, select, number field, checkbox
  and an unsaved API Key input; saving or reverting clears it.
- **Restore window size.** The sidebar now has a “恢复窗口大小” button directly
  above the UI-scale selector. It restores the project default window size
  (1600×1200), first returning a maximized/fullscreen window to normal mode,
  and respects the current UI scale's minimum window size. The restored size
  is saved to `user://config.cfg`.
- **Adjacent key and OCR actions.** The API Key input, “保存密钥” and
  “清除已保存密钥” now share one inline row, with the buttons immediately
  adjacent on the right (no action-button grid). “刷新环境信息” and
  “准备 OCR 环境与模型” likewise share one left-aligned adjacent row below
  the OCR status instead of the 12-column button grid.
- **README screenshots.** Added exactly two GUI images to the README preview:
  one work-page screenshot (`assets/gui-work.png`) and one config-page
  screenshot (`assets/gui-config.png`).
- **Right-aligned config footer actions.** The config footer status remains on
  the left, while “恢复默认设置” and “保存配置” now keep their natural widths,
  sit immediately adjacent and align to the right content edge without using
  the 12-column action grid. The now-unused leading/grid-slot branch was
  removed from `ActionButtonGrid`.
- **OCR environment controls moved to Config.** The OCR settings card now
  shows the current environment/model status with refresh and
  “准备 OCR 环境与模型” actions. About is read-only and refreshes the
  environment probe when shown. Backend guidance points to the new location.
- **Theme and shared-component cleanup.** Removed the eight unused theme
  types (TrendChart, Switch, LongPressButton, DataTable,
  CircularProgressBar, MultiTrendChart, PartitionIndicator, IntensityMap)
  plus chart, colormap and intensity-map tokens. Added shared `PageFrame`,
  `SettingRow`, `FormGrid`, `ActionButton`, `ActionButtonGrid` and
  `StatusText` components; page scripts no longer hard-code colors, font
  overrides or layout sizes.
- **Validation.** Godot probes cover 1440p/125%, minimum size, inline labels,
  elastic span expansion followed by wrapping, balanced orphan handling,
  all four button-grid capacities, compact control widths, checkbox hit areas,
  dirty state, 150% UI scaling, footer alignment, sidebar restore-window
  control (button position and actual 1400×900 → 1600×1200 restore), adjacent
  key/OCR action rows and fake OCR-environment messages.
  Full offline suite: **396 tests OK (2 skipped**: uv is unavailable for the
  lock freshness check and OpenCV is not installed for the optional crop
  test). Version remains 2.5.0; no real backend, config, key, OCR or API was
  used.

## 2.5.0 — 2027-01-02

- **Multi-book OCR handoff, enabled by default with no switch.** A GUI folder
  queue may now start the next book's OCR as soon as the previous book finishes
  OCR quality checks, text cleanup and document reconstruction. The previous
  worker continues with automatic glossary generation, translation, optional
  paragraph merge and Markdown export, so those later stages overlap the next
  book's OCR. The CLI still processes one folder per run.
- **One OCR gate and failure/cancellation isolation.** The backend allows at
  most one worker at a time to be in OCR or text cleanup. A new
  `ocr_organized` worker event is emitted only after the parsed document has
  been written; the backend starts the next queued book on that event and
  ignores duplicate handoffs. A book that finishes, fails or is cancelled
  before the handoff releases the OCR slot for the next one. Stopping a book
  terminates only its worker, and Stop All cancels waiting books before
  terminating active workers. The OCR handoff itself adds no switch or schema
  change.
- **Global API concurrency cap (`api.max_concurrency`).** New setting, default
  **256**, limits simultaneous API requests across every book and every API
  stage (translation, paragraph merge and automatic glossary/Search). The
  allowed maximum depends on the selected main model: **deepseek-flash:
  2000**, **deepseek-v4-pro: 400**. The value must be **strictly greater**
  than both `translation.concurrency` and `paragraph_merge.concurrency`;
  configuration load/save, backend `config_set`, CLI `--max-concurrency` and
  the GUI enforce this. Switching to a lower-ceiling model clamps the GUI
  value. The Godot backend runs a loopback permit coordinator; every worker
  API client acquires one permit per HTTP attempt and releases it on success,
  failure, retry or process exit. Workers of API-active books share capacity
  equal to the smallest snapshot among them; parse-only/export-only workers
  do not consume it. Each book also keeps its own OCR lane and per-stage
  concurrency settings. `CONFIG_SCHEMA_VERSION` remains 6.
- **Resource scope documented.** Already-handed-off books may continue their
  later stages together; their API requests are bounded by the shared total
  cap above. README, DEVELOPMENT and GUI text describe the behavior. The work
  page stage bars
  are stored per folder: selecting a queue row shows that folder's OCR,
  translation and merge progress, and background updates for other folders no
  longer move the bars. With no row selected they follow the most recent
  update. Each queue row keeps its own status and overall percentage.
- **Tests and validation.** Added coverage for the OCR-organized callback
  boundary, worker event emission, idempotent handoff, three-book chained
  overlap, cancellation of a queued book, Stop All ordering, and release of
  the OCR slot when a worker fails before the handoff. The Godot work-progress
  probe now also covers per-folder accumulation, selection pinning, switching
  between completed and parse-only jobs, background updates, rerun reset,
  cancellation and removing the selected row. Added cross-process limiter
  tests (loopback coordinator, permit wait/release, limit increase,
  cancellation and bad tokens), API-client acquire/release coverage, strict
  single-book/model-bound validation in config/CLI/backend, and GUI ceiling
  checks for flash 2000 / pro 400. Full offline suite:
  **393 tests OK (1 skipped)**, the optional OpenCV crop test skipped; the three Godot
  4.7.2 headless smoke/layout/work-progress probes passed. Release check
  (including the `uv.lock` check), `compileall`, `git diff --check` and Ruff
  unused-code checks also passed. No real OCR, DeepSeek, Search, config,
  API key or book output was used or modified.

## 2.4.0 — 2027-01-02

- **One shared-model OCR worker with page lanes.** Replaced the 2.3.0 pool of
  independent full OCR worker processes with one persistent OCR process that
  loads exactly one detector, one 48px recognizer, one CUDA context and one
  PyTorch cache pool. Inside the worker, a detection/layout thread and a
  recognition thread are connected by a bounded queue; the engine now routes
  concurrent requests by id, so several page lanes can use the same model.
  Recognition remains serial and the 48px inputs, `chunk_size=16`, `beams_k=5`,
  `max_seq_length=255`, reading order, cache format and OCR signature are
  unchanged.
- **`ocr.lanes` replaces the old K worker setting.** New configuration key
  `ocr.lanes` (default **1**, allowed **1–2**), CLI `--ocr-lanes`, Godot config
  label “OCR 流水线 lane 数”, backend whitelist and sample config updated.
  `lane=1` keeps one page at a time; `lane=2` allows two pages in flight so CPU
  detection/preprocessing overlaps 48px recognition on the GPU. Schema 5
  configurations are backed up and migrated to schema 6 by mapping the old
  `ocr.concurrency` to lanes (1/2 preserved, 3/4 clamped to 2). Summary reports
  now record `lanes`, `lanes_used`, `workers_used`, `model_sharing` and
  `devices`; page-local failure, continue/restart, fatal worker error,
  cancellation and idempotent close semantics were preserved for the shared
  engine.
- **Measured speed and memory.** On the same RTX 4060 8 GB machine and
  fixed 84-page set (78 OCR pages), OCR phase time dropped from **184 s**
  (lane=1) to **159 s** (lane=2), about **13.6% faster**, with 78/78
  `ocr_raw` outputs identical and peak total GPU memory about 3.8 GB in both
  runs. The full 207-image book (199 OCR pages) completed its OCR phase in
  **398 s** (6m38s; total wall time about 401 s), versus the historical K=1
  time of 465 s OCR / 468 s total (7m45s / 7m48s) — about **14.4% faster**
  — and the former K=2 OCR time of 696 s; 199/199 OCR pages matched and peak
  GPU memory was 4339 MiB. The old two-process/uncapped-K2 memory blow-up
  was not observed. README/DEVELOPMENT
  document the recommendation of at least 4 GB GPU memory for GPU OCR and at
  least 6 GB for `lane=2`, plus the fact that gains depend on hardware and
  desktop/remote-desktop memory use.
- **Tests and validation.** Config/schema migration, CLI, Godot backend/GUI
  contract, engine multi-request correlation, shared-engine pipeline lane
  overlap/order/failure/cancel behavior, and the full offline suite were
  updated and run. The prototype and integration benchmarks live under the
  gitignored `experiments/` directory; the historical 2.3.0 independent-worker
  experimental implementation is superseded by this release.

## 2.3.0 — 2027-01-02

- **Same-book, page-level OCR concurrency.** Added `ocr.concurrency` (default
  and recommended **1**, allowed 1–4; values above 1 are experimental and
  should be used only when a local benchmark is faster). A single
  pipeline task now starts `min(K, pending pages)` persistent full OCR workers
  (NDLOCR-Lite detection/layout/reading order + 48px recognition) and hands
  pages out dynamically. Each worker is owned by one lane thread; the main
  thread remains the only writer of `work/ocr_raw/`, manifest, logs and
  progress. K=1 keeps the historical serial stop-on-error section. Worker
  startup is parallel and closes already-started siblings if any worker fails
  to initialize. Page-local failures mark the page failed and, with
  `continue_on_page_error`, restart the lane on the same engine; default mode
  stops dispatch, drains in-flight successes and raises the lowest failed page
  (fatal errors win). Worker crash/timeout/closed-process errors
  (`NDLOCR48WorkerError`) abort the OCR pass even in continue mode and leave
  the current page pending. Cancellation closes every worker; completed pages
  keep their cache. Device differences are reported, and an all-CPU parallel
  run logs a contention warning. No OCR model, reading order, 48px parameter,
  cache format or OCR signature changed; `CONFIG_SCHEMA_VERSION` remains 5.
  `run_summary.json` records OCR concurrency, workers used and actual devices.
  Exposed in the sample config, CLI (`--ocr-concurrency`), Godot config page
  (1–4, default 1), backend whitelist and offline tests.
  A real same-book comparison (199 OCR pages, both workers reporting `cuda`)
  measured K=2 at 11m36s versus K=1 at 7m54s (7m45s on a later K=1 regression
  run, back to the pre-concurrency serial level), about 47% slower, with 199/199
  per-page `ocr_raw` outputs identical. The full-worker pool therefore suffers
  GPU contention on that machine; the default stays 1, K>1 is documented as
  experimental, and a WARN is logged when K>1 uses CUDA.
- **Logging and GUI log display.** `Reporter` now writes a concise
  `work/logs/run.log` (real `INFO`/`WARN`/`ERROR` levels, run header, stage
  start/end durations, aggregate progress, real warnings/errors, final results
  and relative report locations) and a complete local `work/logs/run_detail.log`
  containing routine diagnostics too (per-page OCR, per-batch merge start/end,
  per-chunk translation completion, glossary revision names, full paths, and
  unexpected DEBUG lines). Both logs rotate independently under the same
  retention setting. GUI/CLI callbacks receive `(message, level)` and never
  receive detail/DEBUG messages; the work page colours real warning/error
  lines and adds three stage progress bars (OCR / translation / paragraph
  merge) driven by a new `phase_percent` field; prepare/cleanup/glossary/export
  do not get bars.  The queue column's overall percent and its 94% mapping
  during merge remain unchanged, and merge progress is reported as its own
  `merge` phase so it drives the merge bar without resetting the translation
  bar.
  Default logs no longer include works-specific term candidate/revision
  names or full user paths, no longer repeat clock times in stage lines, no
  longer print the misleading pre-OCR "body pages 0" summary or historical
  version notes, and per-chunk progress is phrased as "chunk N complete
  (cumulative M/T)". The backend no longer broadcasts DEBUG logs to the GUI.
  Glossary generation now logs the start of its four sub-stages (candidate
  extraction, Wikipedia search, final generation, final review) so the user
  can tell which part of the long glossary stage is running.
  Obsolete "old version / PaddleOCR removed" notes were removed from the
  About and Config pages, and the About page plus `project.godot` description
  now say DeepSeek instead of multi-API.
  Other GUI redesign items from the 2026-12-30 review were intentionally not
  implemented.
- **Documentation.** `README.md` was rewritten as a user-facing guide (what it
  does, quick start, common settings, output/log layout, limitations,
  troubleshooting, copyright/licence). Implementation details, the complete
  config reference, full CLI reference, prompt/audit design, OCR worker-pool
  internals, Godot protocol, testing and release checks moved to the new
  public `DEVELOPMENT.md`. Added `DEVELOPMENT.md` to release-check required
  files; sample config and UI contract tests updated. Known limitation
  `quality_signature` not covering ruby settings is documented in
  `DEVELOPMENT.md`.
- **Verification.** Offline suite **372 tests OK** (1 skipped: OpenCV crop test
  in the minimal environment); Godot 4.7.2 headless smoke and config-layout
  probe passed; `scripts/check_release.py`, `uv lock --check`, `compileall`,
  ruff F401/F811/F821/F841 and `git diff --check` passed. No real
  DeepSeek/Search/OCR calls were made; real `config.json`, API key, model
  cache and book outputs were not modified. An independent read-only audit was
  commissioned for the implementation. Final verdict: **PASS WITH MINOR
  ISSUES**; the term-name leakage (HIGH) and all MEDIUM/LOW findings were
  addressed before hand-off (term-bearing consistency details now go only to
  `run_detail.log`, default/GUI get an aggregate WARN; OCR error text is
  path-sanitized in the default log; GUI progress resets on early
  failure/cancel; KeyboardInterrupt precedence and missing tests fixed).

## 2.2.0 — 2026-12-29

- **In-book translation concurrency.** The main translation now runs a bounded
  window of independent chunks (`translation.concurrency`, default **64**,
  allowed 1–256; 1 restores strict serial execution). Each worker keeps the
  existing prompt, glossary, context, reasoning, audit and cache-key rules;
  the calling thread commits each completed chunk's disjoint blocks and rebuilds
  report rows in original chunk order.
  Identical chunk fingerprints are serialized per fingerprint and share the
  first success or terminal failure, so concurrent duplicates do not issue a
  second cache-miss request; multiple failures are reported deterministically
  (lowest chunk index raised, additional failures logged).
  A failed chunk stops scheduling new chunks and is re-raised after in-flight
  work drains. The default follows the verified DeepScribe-style bounded pool;
  the effective concurrency is capped by the number of chunks.
- **In-book paragraph-merge concurrency.** Merge batches now run through a
  bounded pool (`paragraph_merge.concurrency`, default **64**, allowed 1–256).
  Batch prompts remain independent; anchor stitching still runs in original
  batch index order after results are collected. Cache hits, per-batch
  fallback, truncation handling, consecutive-failure/fatal-error early stop,
  progress, warnings and summary counts remain visible. Unsent batches after
  an early stop are still recorded as failed fallbacks. Consecutive
  non-truncation failures are evaluated against the original batch-index
  prefix (truncation neither counts nor resets); while an unresolved failure
  streak exists, dispatch pauses and advances only the next batch needed to
  decide it. The historical serial semantics are retained when concurrency is
  set to 1; with multiple workers, already in-flight batches can still finish,
  and a success can refill a free slot before a slower earlier failure is
  observed. After such a failure is observed, the gate stops further
  speculative dispatch until the ordered prefix resolves.
- **Thread-safety hardening for shared state.** `TranslationCache` now uses a
  locked SQLite connection (`check_same_thread=False`), the paragraph-merge
  cache locks its in-memory entries and saves, `ApiClient` serializes call,
  usage and retry-stat updates and log callbacks (and widens the httpx
  connection pool to the configurable cap), and `Reporter` serializes run-log
  writes and UI callbacks. Translation and merge services keep callback and
  counter locks where needed. No prompt, reasoning, context, cache-fingerprint
  or output-contract changes were made.
- **Configuration, CLI and GUI.** Added `translation.concurrency` and
  `paragraph_merge.concurrency` to the sample config and configuration
  normalization, CLI (`--translation-concurrency`, `--merge-concurrency`),
  Godot config page, backend whitelist and GUI contract tests. Existing
  configs without these fields load with the default 64. Reports and run logs
  record the effective concurrency. `CONFIG_SCHEMA_VERSION` stays 5.
- **Scope.** This release adds concurrency within one book and stage only.
  OCR remains serial; automatic glossary generation still precedes and gates
  translation; translation and paragraph merge still do not overlap; CLI/GUI
  job queues remain serial across books; chapter splitting is still out of
  scope. Account concurrency limits are admission limits, not a guarantee of
  constant per-request speed; docs recommend lowering concurrency if 429s,
  queueing or latency appear.
- **Verification.** Offline suite **352 tests OK** (1 skipped: OpenCV crop test
  in the minimal environment); `scripts/check_release.py`, `uv lock --check`,
  `compileall`, ruff F401/F811/F821/F841 and `git diff --check` passed. An
  independent read-only subagent review was commissioned; its findings and
  re-review are recorded in `docs/continuation-prompt.md`. No real
  DeepSeek/OCR calls were made and real config/Key/outputs were not modified.

## 2.1.0 — 2026-12-28

- **OCR reading order is trusted end to end.** `ndlocr48` assigns
  `source_index` to every line from the backend's own output; the compact OCR
  cache stores it, line-copy helpers preserve it, and `order_lines()` uses it
  directly. Only line lists without complete source order (older caches or
  imported lines) use the independent geometric fallback: recursive XY-cut by
  projection gaps plus overlap clustering with the writing direction decided
  per region.
- **Independent rewrite of `ocr_engine.py` and `quality.py`.** Removed the
  legacy PaddleOCR payload extraction (`rec_texts`/`rec_polys`/`res`),
  `jsonable`, `find_key` and generic box normalisation; `extract_lines()`
  now accepts only the project's own compact `{"lines":[...]}` contract and
  validates finite numbers. Furigana splitting now uses local evidence
  relative to one nearby non-kana base line (kana-only, smaller thickness,
  right of a vertical column or above a horizontal line, along-line overlap
  and adjacency); it supports horizontal pages and keeps boxes without
  strong evidence in the body. Quality scoring was restructured into
  confidence, text-plausibility and length signals with a multiplicative
  plausibility score.
- **Line-level quality hints and quieter short-page handling.** Manifest pages
  and `ocr_quality.md` now record `text_plausibility`, minimum line
  confidence, low-confidence line count, decoration-line count and
  `suspicious_lines` (weak hints only — never auto-deleted or re-OCR'd).
  Quoted silence such as `「……」` is protected from the decoration rule.
  A clearly short body page whose confidence/plausibility are normal is
  marked as non-blocking `short_page` instead of `length_review`; short pages
  with weak confidence/plausibility stay `length_review`.
  `QUALITY_ALGORITHM_VERSION` becomes `quality-v3`; a normal run
  re-evaluates cached OCR lines without reloading the OCR engine.
- **Additional shipping-code similarity cleanup.** `text_processing.py`'s
  correction table (previously the same four-field rule structure and five
  regex rules as a reference project) is now a set of explicit
  string/context transformations with stable report labels; `audit.py`'s
  kana counting, distinctive-line selection and five audit checks were split
  into independent helpers with unchanged behaviour and thresholds; the ruby
  review-row construction uses a segmented `_ruby_record()` helper. An
  independent similarity review found no remaining non-trivial identical
  fragments in the current shipping Python; historical commits and old
  releases still contain earlier code and would need authorization or history
  cleanup before redistribution.
- **Tests/version:** offline suite **342 tests OK** (1 skipped; OpenCV crop
  test in the minimal environment); `version=2.1.0`. No real DeepSeek/OCR
  calls were made; real `config.json`, user outputs and old outputs were not
  modified. `CONFIG_SCHEMA_VERSION` stays 5.
- **Copyright and acceptable-use notice.** Added [`COPYRIGHT.md`](COPYRIGHT.md)
  and a prominent README section. Users must own or be authorized to process
  the input materials and output text, have full control over their use, and
  bear all consequences and third-party claims arising from their use.
  Prohibited uses, third-party model/API responsibility, loss allocation and
  team/organization compliance duties are stated explicitly; the software
  license does not grant rights to input or output text.
  `scripts/check_release.py` now requires this notice.

## 2.0.1 — 2026-12-28

- **Paragraph merge output allowance.** Removed the fixed 8192 `max_tokens`
  cap for the optional paragraph-merge stage. It now uses the main API's
  configured `api.max_output_tokens` (default 65536), because thinking tokens
  count toward `max_tokens`.
- **A truncated merge batch no longer stops the remaining batches.**
  `ResponseTruncated` is batch-specific and is excluded from the
  consecutive-failure early stop: that batch keeps its original paragraphs
  and later batches are still requested. Fatal API errors still stop
  immediately, and two consecutive other request failures still stop early.
  Truncated output is never cached.
- **Merge reasoning now defaults to `high`.** Changed the default and
  fallback from `off` to `high` in the config dataclass, normalization,
  migration, CLI help, example config and GUI hints/fallbacks. An explicitly
  saved `off/low/max` is preserved; the retired `inherit` value maps to
  `high`. `CONFIG_SCHEMA_VERSION` stays 5.
- **OCR worker encoding hardening.** The `ndlocr48` subprocess now gets
  `PYTHONUTF8=1`/`PYTHONIOENCODING=utf-8` so the JSON-lines channel cannot
  fall back to a Windows ANSI code page on non-UTF-8 locales.

## 2.0.0 — 2026-12-28

- **Single OCR backend.** `ndlocr48` (NDLOCR-Lite detection/layout +
  manga-image-translator 48px line recognizer) is the only product backend.
  Removed the legacy 24px NDLOCR-Lite and PaddleOCR backends, their CLI
  options, configuration fields, automatic enhanced re-recognition and
  related modules/dependencies.
- **Configuration schema 5.** Schema 4→5 first backs up the old file, then
  removes retired OCR keys and pins `ocr.backend=ndlocr48`; API key ciphertext
  and other settings are preserved. `CONFIG_SCHEMA_VERSION=5`.
- **OCR environment installer.** `scripts/install_ndlocr48.py` creates an
  isolated OCR virtual environment from the persistent base Python with
  pinned model/source files and SHA-256 checks. Detection uses ONNX Runtime
  CPU; the 48px recognizer uses PyTorch on CUDA when available, otherwise
  CPU. The main environment keeps minimal dependencies.
- **Quality flow.** Low-confidence pages are marked `blocking_review`;
  short pages are marked `length_review` or, when high-confidence and
  plausible, non-blocking `short_page`. No enhanced image variants or
  automatic re-recognition are generated.

## 1.8.0 — 2026-12-28

- **Combined `ndlocr48` engine.** NDLOCR-Lite 2.0.0 detects text lines,
  layout and reading order; the 48px AR recognizer from
  `manga-image-translator` recognizes each line from the original page with
  coordinates preserved. Installer selects CPU/CUDA builds, verifies model
  files and records a pinned algorithm signature. Configuration, CLI,
  manifest signature and GUI/About defaults updated.

## 1.7.0 — 2026-12-28

- **Local NDLOCR-Lite OCR.** Replaced the PaddleOCR default with an isolated
  local NDLOCR-Lite worker (JSON-lines protocol, Unicode paths, folio/page
  number filtering) to improve vertical Japanese punctuation and small kana.
- **Translation prompt v4.** Added dialogue/quote/speaker and
  idiom/context rules; paragraph-merge prompt strengthened against merging
  different speakers.

## 1.6.6 — 2026-12-27

- **Pronoun evidence rule.** Main translation prompt v3 only uses he/she
  pronouns when supported by explicit source facts, reliable forms of
  address or human-authored book notes.
- **Context default 100 + schema 4.** `translation.context_paragraphs`
  defaults to 100; schema 3→4 upgrades only the old explicit default 50.
- **Character notes template.** Added
  [`examples/character-notes.template.md`](examples/character-notes.template.md);
  notes are human-maintained and never auto-generated.
- **Translation benchmark tool.** Added an offline fixed-sample regression
  benchmark with source hashes, pre-registered regex checks and manual review
  lists.
- **Audit fix.** Short aliases fully covered by a longer glossary form no
  longer cause false missing-target warnings.

## 1.6.5 — 2026-12-27

- **Glossary generation v4.** Added candidate extraction, final generation
  and high-risk review stages; coverage expanded to recurring domain terms
  and ambiguous names; Wikipedia search limited to Japanese and Chinese
  Wikipedia.
- **Reasoning default `max`.** Main translation and automatic glossary use
  `reasoning_mode=max` by default.
- **Candidate review flow.** Translation can optionally extract glossary
  candidates to a pending JSONL file; approval is explicit and never
  overwrites existing entries.

## 1.6.4 — 2026-12-27

- **Search-only Wikipedia evidence.** Automatic glossary uses Search
  `need_content=true` with a strict `ja.wikipedia.org` / `zh.wikipedia.org`
  host whitelist; the Fetch path is no longer used by glossary generation.

## 1.6.3–1.6.0 — 2026-12-27

- **DeepSeek-only model policy (1.6.0).** Translation and glossary generation
  use DeepSeek's OpenAI-compatible Chat Completions API with
  `deepseek-flash` / `deepseek-v4-pro`; legacy providers are migrated to
  DeepSeek settings.
- **Parse-then-glossary stage (1.6.0).** Glossary generation runs after OCR
  parsing and before translation, can be disabled via
  `glossary_generation.enabled` or `--no-auto-glossary`, and never overwrites
  manual glossaries.
- **Proofreading workflow removed (1.6.1).** Machine-only translation
  snapshots are retained for `--export-only`; no human review fields or
  import path remain.
- **Paragraph merge anchor overlap (1.6.2).** Adjacent merge batches share
  one anchor block so paragraphs spanning a batch boundary can be joined;
  layout/cache schema is versioned and `--export-only` replays saved layout.
- **Robust restart and validation (1.6.3).** Translation caches are keyed by
  source, glossary, model, prompt, temperature and context; audit/retry
  workflows report failures visibly and never cache invalid output.

## Earlier releases

- Established the folder-input, serial OCR → cleanup → translation → Markdown
  pipeline; the Godot 4.7 desktop GUI and Python WebSocket backend; SQLite
  translation cache; versioned prompt bundles; glossary JSON/text formats;
  deterministic `[BLK:n]` validation; DPAPI-encrypted API keys; and offline
  unit/protocol tests.
