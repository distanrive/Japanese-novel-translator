"""Command-line entry point for the folder-to-Markdown pipeline."""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

from . import __version__
from .api_client import list_api_models, test_api_connection
from .api_providers import (
    DEEPSEEK_MODELS,
    provider_label,
)
from .config import ConfigError, load_config
from .errors import ApiError, MissingApiKeyError, ModelPreparationError
from .glossary import GlossaryError, load_glossary, save_glossary
from .glossary_candidates import (
    GlossaryCandidateError,
    apply_candidate_approvals,
    load_glossary_candidates,
    write_glossary_candidates,
)
from .ndlocr48_setup import ocr48_status, prepare_ndlocr48
from .pipeline import append_fatal_error_log, run_pipeline
from .quality import QualityGateError
from .reasoning import DEEPSEEK_REASONING_MODES


def default_output_dir(input_dir: Path) -> Path:
    input_dir = Path(input_dir).expanduser().resolve()
    return input_dir.parent / f"{input_dir.name}_output"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python main.py",
        description="将扫描版日文轻小说图片文件夹 OCR 并翻译为带插图的 Markdown。",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-i", "--input", help="输入文件夹（只接受文件夹）")
    parser.add_argument("-o", "--output", help="输出文件夹（默认：输入文件夹同级的 <文件夹名>_output）")
    parser.add_argument("--config", help="配置文件路径（默认：项目根目录 config.json）")
    parser.add_argument("--parse-only", action="store_true", help="只做 OCR 并导出日文 Markdown，不翻译")
    parser.add_argument("--force-ocr", action="store_true", help="忽略 OCR 缓存，重新识别所有页面")
    parser.add_argument(
        "--continue-on-page-error",
        action="store_true",
        help="OCR 单页失败时记录失败页并继续其余页（默认失败即停；失败页不会进入导出）",
    )
    parser.add_argument(
        "--reuse-ocr",
        action="store_true",
        help="只复用兼容且齐全的 OCR 缓存，不加载 OCR 引擎；缺失时明确失败",
    )
    parser.add_argument(
        "--translate-only",
        action="store_true",
        help="复用 OCR 缓存后只执行翻译阶段（仍会导出；缺失 OCR 缓存时失败）",
    )
    parser.add_argument(
        "--export-only",
        action="store_true",
        help="不调用 OCR/翻译 API，只从缓存 OCR 与机器译文快照重新导出",
    )
    parser.add_argument(
        "--ndlocr48-python",
        help="NDLOCR+48px 虚拟环境的 python.exe 路径（默认使用 .cache/ndlocr48-venv）",
    )
    parser.add_argument(
        "--ndlocr48-device",
        choices=["auto", "cpu", "cuda"],
        help="NDLOCR+48px 识别设备：auto（默认）/cpu/cuda",
    )
    parser.add_argument(
        "--ocr-lanes",
        type=int,
        metavar="N",
        help="OCR 页面流水线 lane 数（1–2，默认 1；共享同一个模型进程，1=串行，2=检测与识别重叠，至少 6 GB 显存）",
    )
    parser.add_argument(
        "--model",
        choices=list(DEEPSEEK_MODELS),
        help="覆盖配置中的 DeepSeek 模型（deepseek-flash / deepseek-v4-pro）",
    )
    parser.add_argument("--strict", action="store_true", help="启用严格 OCR 质量检查，有待复核页时停止翻译")
    parser.add_argument("--glossary", help="覆盖配置中的术语表路径")
    parser.add_argument("--series-glossary", help="系列级术语表路径（本书术语表可覆盖未锁定项）")
    parser.add_argument(
        "--extract-glossary",
        action="store_true",
        help="翻译后额外提取术语候选到 work/glossary_candidates.jsonl（默认关闭，不自动修改正式表）",
    )
    glossary_generation = parser.add_mutually_exclusive_group()
    glossary_generation.add_argument(
        "--auto-glossary",
        action="store_true",
        help="本次开启解析后、翻译前的自动术语表生成（默认按配置，开启）",
    )
    glossary_generation.add_argument(
        "--no-auto-glossary",
        action="store_true",
        help="本次跳过解析后、翻译前的自动术语表生成",
    )
    parser.add_argument(
        "--apply-glossary-candidates",
        metavar="FILE",
        help="显式批准术语候选文件，并用 --glossary 指定目标术语表（JSON）",
    )
    parser.add_argument(
        "--candidate-ids",
        default="",
        help="与 --apply-glossary-candidates 一起使用：仅批准逗号分隔的候选 ID；省略表示全部 pending",
    )
    parser.add_argument("--prompt", help="自定义提示词 JSON 路径（覆盖内置版本化提示词）")
    parser.add_argument("--style-notes", help="项目翻译说明/语气表文本文件路径")
    parser.add_argument(
        "--context-paragraphs",
        type=int,
        help="翻译上下文：当前分块前后各取最近 N 个完整原文段落（0=关闭，默认 100）",
    )
    parser.add_argument("--max-source-chars", type=int, help="单个翻译分块的最大日文源文字符数")
    parser.add_argument("--max-blocks", type=int, help="单个翻译分块的最大文本块数")
    parser.add_argument(
        "--translation-concurrency",
        type=int,
        help="主翻译同时进行的请求数（1–256，默认 64；1=串行）",
    )
    parser.add_argument(
        "--max-concurrency",
        type=int,
        help=(
            "所有书本、所有 API 阶段合计的同时在途请求上限（默认 256；"
            "flash 最大 2000，pro 最大 400；不得低于翻译/合并并发数）"
        ),
    )
    parser.add_argument(
        "--reasoning-mode",
        choices=list(DEEPSEEK_REASONING_MODES),
        help="覆盖主翻译的 DeepSeek 思考设置（off 关闭；low/high/max；默认 max）",
    )
    merge_toggle = parser.add_mutually_exclusive_group()
    merge_toggle.add_argument(
        "--merge-paragraphs",
        action="store_true",
        help="启用可选的模型段落合并（仅输出分组，不改写译文；默认关闭）",
    )
    merge_toggle.add_argument(
        "--no-merge-paragraphs",
        action="store_true",
        help="本次运行关闭配置中的段落合并",
    )
    parser.add_argument(
        "--merge-source",
        choices=["translation", "secondary"],
        help="段落合并模型：translation=与主翻译 API 相同；secondary=使用第二模型",
    )
    parser.add_argument(
        "--merge-model",
        choices=list(DEEPSEEK_MODELS),
        help="覆盖第二模型名（DeepSeek 模型；必须显式填写，不会自动降级）",
    )
    parser.add_argument(
        "--merge-reasoning-mode",
        choices=list(DEEPSEEK_REASONING_MODES),
        help="段落合并调用的独立思考档位（off/low/high/max，默认 high；不影响主翻译）",
    )
    parser.add_argument(
        "--merge-batch-blocks",
        type=int,
        help="段落合并每批最多输入多少个文本块（1–200）",
    )
    parser.add_argument(
        "--merge-concurrency",
        type=int,
        help="段落合并同时进行的批次数（1–256，默认 64；1=串行）",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--test-connection",
        action="store_true",
        help="测试当前 API 配置（最小请求，不启动 OCR/翻译、不保存配置）",
    )
    mode.add_argument(
        "--list-models",
        action="store_true",
        help="获取当前 API 的可用模型列表（不启动 OCR/翻译）",
    )
    mode.add_argument(
        "--check-models",
        action="store_true",
        help="只检查本地 NDLOCR+48px 环境/模型完整性，不下载、不启动 OCR",
    )
    mode.add_argument(
        "--prepare-models",
        action="store_true",
        help="创建/修复本地 NDLOCR+48px 环境并校验模型（可联网；自动测试不调用）",
    )
    parser.add_argument("--json", action="store_true", help="与 API/模型工具模式一起输出 JSON")
    parser.add_argument("--debug", action="store_true", help="发生异常时打印完整堆栈")
    return parser


def _apply_api_overrides(config, args) -> None:
    """Apply CLI API overrides (DeepSeek official models only)."""

    if args.model:
        config.api.model = args.model


def _apply_merge_overrides(config, args) -> None:
    """Apply optional paragraph-merge overrides without picking a low tier."""

    merge = config.paragraph_merge
    # Only an explicit second model implies the secondary source.  The merge
    # reasoning level is independent and applies to either model source.
    if args.merge_model is not None:
        merge.api_source = "secondary"
    if args.merge_source:
        merge.api_source = args.merge_source
    if args.merge_model is not None:
        merge.model = args.merge_model
    if args.merge_reasoning_mode:
        merge.reasoning_mode = args.merge_reasoning_mode
    if args.merge_batch_blocks is not None:
        merge.batch_blocks = args.merge_batch_blocks
    if args.merge_concurrency is not None:
        merge.concurrency = args.merge_concurrency
    if args.merge_paragraphs:
        merge.enabled = True
    if args.no_merge_paragraphs:
        merge.enabled = False


def _print_api_failure(exc: Exception, args) -> int:
    if args.json:
        payload = {
            "ok": False,
            "error": str(exc),
            "error_kind": getattr(exc, "kind", "api"),
        }
        status = getattr(exc, "status", None)
        if status is not None:
            payload["status"] = status
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"错误：{exc}", file=sys.stderr)
        if args.debug:
            traceback.print_exc()
    return 1


def _run_api_utility(args, config) -> int | None:
    if not args.test_connection and not args.list_models:
        return None
    try:
        if args.test_connection:
            result = test_api_connection(config)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(
                    f"连接成功：{provider_label(result.get('provider', config.api.provider))}"
                    f" / {result.get('model', config.api.model)}"
                    f"（{result.get('protocol', config.api.protocol)}，"
                    f"{result.get('latency_ms', 0)} ms）"
                )
        else:
            result = list_api_models(config)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                models = result.get("models", [])
                for model in models:
                    model_id = model.get("id") if isinstance(model, dict) else str(model)
                    if model_id:
                        print(model_id)
                if not models:
                    print("服务商未返回模型，请手动填写模型名。", file=sys.stderr)
        return 0
    except ApiError as exc:
        return _print_api_failure(exc, args)
    except Exception as exc:  # noqa: BLE001 - concise CLI error
        return _print_api_failure(exc, args)


def _run_glossary_approval(args, config) -> int | None:
    if not args.apply_glossary_candidates:
        return None
    try:
        target_raw = args.glossary or config.translation.glossary_path
        if not target_raw:
            raise GlossaryError("请用 --glossary 指定要更新的 JSON 术语表")
        target = Path(target_raw).expanduser()
        if not target.is_absolute() and not target.exists():
            target = (Path.cwd() / target).resolve()
        existing = load_glossary(target) if target.exists() else []
        candidate_path = Path(args.apply_glossary_candidates).expanduser()
        if not candidate_path.is_file():
            raise GlossaryCandidateError(f"术语候选文件不存在：{candidate_path}")
        candidates = load_glossary_candidates(candidate_path)
        requested = {
            item.strip()
            for item in str(args.candidate_ids or "").split(",")
            if item.strip()
        }
        entries, updated, counts = apply_candidate_approvals(
            existing,
            candidates,
            approved_ids=requested or None,
        )
        if counts["approved"] > 0:
            save_glossary(target, entries)
        write_glossary_candidates(candidate_path, updated)
        payload = {
            "ok": True,
            "glossary": str(target),
            "candidates": str(candidate_path.resolve()),
            "total_entries": len(entries),
            **counts,
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(
                f"术语表已更新：{target}；新增 {counts['approved']} 条，"
                f"已存在 {counts['already_exists']} 条，"
                f"锁定冲突 {counts['locked_conflict']} 条。"
            )
        return 0
    except (GlossaryError, GlossaryCandidateError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - concise CLI error
        return _print_api_failure(exc, args)


def _run_model_utility(args, config) -> int | None:
    if not args.check_models and not args.prepare_models:
        return None
    try:
        result = (
            prepare_ndlocr48(config)
            if args.prepare_models
            else ocr48_status(config)
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            for item in result.get("models", []):
                state = {
                    "ready": "就绪",
                    "missing": "缺失",
                    "corrupt": "损坏",
                }.get(str(item.get("state")), str(item.get("state")))
                target = item.get("target_dir")
                print(f"{item.get('id')}：{state}（{target}）")
                for error in item.get("errors") or []:
                    print(f"  - {error}")
            for message in result.get("messages") or []:
                print(message)
            if result.get("ready"):
                print("OCR 模型完整性检查通过。")
        return 0 if result.get("ready") else 1
    except ModelPreparationError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"错误：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - concise CLI error
        print(f"错误：{exc}", file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        if "备份" in str(exc):
            print(
                "请修复该文件、恢复备份，或确认不需要旧配置后删除它再重试。",
                file=sys.stderr,
            )
        return 1
    _apply_api_overrides(config, args)
    if args.reasoning_mode:
        config.api.reasoning_mode = args.reasoning_mode
    if args.ndlocr48_python:
        config.ocr.ndlocr48_python = args.ndlocr48_python
    if args.ndlocr48_device:
        config.ocr.ndlocr48_device = args.ndlocr48_device
    if args.ocr_lanes is not None:
        config.ocr.lanes = args.ocr_lanes
    if args.strict:
        config.ocr.strict_gate = True
    if args.glossary:
        config.translation.glossary_path = args.glossary
    if args.series_glossary:
        config.translation.series_glossary_path = args.series_glossary
    if args.extract_glossary:
        config.translation.extract_glossary = True
    if args.auto_glossary:
        config.glossary_generation.enabled = True
    if args.no_auto_glossary:
        config.glossary_generation.enabled = False
    if args.prompt:
        config.translation.prompt_path = args.prompt
    if args.style_notes:
        config.translation.style_notes_path = args.style_notes
    if args.context_paragraphs is not None:
        config.translation.context_paragraphs = args.context_paragraphs
    if args.max_source_chars is not None:
        config.translation.max_source_chars = args.max_source_chars
    if args.max_blocks is not None:
        config.translation.max_blocks = args.max_blocks
    if args.translation_concurrency is not None:
        config.translation.concurrency = args.translation_concurrency
    if args.max_concurrency is not None:
        config.api.max_concurrency = args.max_concurrency
    _apply_merge_overrides(config, args)
    try:
        config.normalize()
    except ConfigError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    glossary_code = _run_glossary_approval(args, config)
    if glossary_code is not None:
        return glossary_code

    model_code = _run_model_utility(args, config)
    if model_code is not None:
        return model_code

    utility_code = _run_api_utility(args, config)
    if utility_code is not None:
        return utility_code

    if not args.input:
        print(
            "错误：请用 --input 指定输入文件夹，或使用 --test-connection / --list-models。",
            file=sys.stderr,
        )
        return 1

    input_dir = Path(args.input).expanduser()
    if not input_dir.exists():
        print(f"错误：输入文件夹不存在：{input_dir}", file=sys.stderr)
        return 1
    if not input_dir.is_dir():
        print("错误：输入必须是文件夹，不能是单个文件。", file=sys.stderr)
        return 1
    output_dir = Path(args.output).expanduser() if args.output else default_output_dir(input_dir)

    try:
        result = run_pipeline(
            input_dir,
            output_dir,
            config,
            parse_only=args.parse_only,
            force_ocr=args.force_ocr,
            continue_on_page_error=args.continue_on_page_error,
            reuse_ocr=args.reuse_ocr,
            translate_only=args.translate_only,
            export_only=args.export_only,
            log_callback=lambda message, level="INFO": print(
                message if level == "INFO" else f"[{level}] {message}",
                flush=True,
            ),
        )
    except QualityGateError as exc:
        append_fatal_error_log(output_dir, exc, input_dir=input_dir)
        print(f"\n{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已停止。已完成页面的 OCR 与译文缓存会保留，重新运行可续跑。", file=sys.stderr)
        return 130
    except MissingApiKeyError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - concise CLI error
        append_fatal_error_log(output_dir, exc, input_dir=input_dir)
        print(f"错误：{exc}", file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 1

    print("\n全部完成。")
    print(f"日文 Markdown：{result.jp_markdown}")
    if result.zh_markdown:
        print(f"中文 Markdown：{result.zh_markdown}")
    print(f"报告目录：{result.reports_dir}")
    print(
        f"页数 {result.page_count}，文本块 {result.text_blocks}，"
        f"插图 {result.image_count}，用时 {result.elapsed_seconds:.1f} 秒"
    )
    merge_summary = getattr(result, "paragraph_merge", {})
    if merge_summary:
        print(
            "段落合并："
            f"{merge_summary.get('source_blocks', 0)} 个文本块 → "
            f"{merge_summary.get('paragraphs', 0)} 个段落，"
            f"API 调用 {merge_summary.get('api_calls', 0)} 次，"
            f"缓存命中 {merge_summary.get('cache_hits', 0)} 批，"
            f"失败回退 {merge_summary.get('failed_batches', 0)} 批"
        )
    for warning in result.warnings:
        print(f"提示：{warning}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
