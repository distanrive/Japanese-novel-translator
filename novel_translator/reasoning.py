"""Provider-specific reasoning / thinking request controls.

The application exposes one user-facing set of levels.  This module is the
single place that translates those levels to the documented wire fields of the
selected provider and protocol.  It is intentionally pure (no network or
secret access) so it can be used by request building, cache fingerprints and
reports alike.

The application default is ``max`` (validated on a complete novel run in
1.6.5).  DeepSeek's own service default when the effort field is omitted is
still ``high``.  The legacy ``auto`` value remains available and keeps the old
request shape (DeepSeek explicitly disables thinking; all other providers
receive no reasoning field and therefore use the model/service default).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .api_providers import (
    PROTOCOL_ANTHROPIC_MESSAGES,
    PROTOCOL_GOOGLE_GEMINI,
    PROTOCOL_OPENAI_CHAT,
    PROTOCOL_OPENAI_RESPONSES,
    normalize_protocol,
    normalize_provider,
)

DEFAULT_REASONING_MODE = "max"
INHERIT_REASONING_MODE = "inherit"
REASONING_MODES: tuple[str, ...] = (
    "auto",
    "off",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)
REASONING_LABELS: dict[str, str] = {
    "auto": "自动（旧行为：DeepSeek 关闭思考）",
    "off": "关闭思考",
    "minimal": "最低（minimal）",
    "low": "低（low）",
    "medium": "中（medium）",
    "high": "高（high）",
    "xhigh": "超高（xhigh）",
    "max": "最高（max）",
    "inherit": "跟随主翻译 API",
}
REASONING_BUDGET_MAX = 65535
_ALIASES = {"none": "off", "default": DEFAULT_REASONING_MODE}

# 1.6.0 is DeepSeek-only.  DeepSeek documents exactly thinking.type
# enabled/disabled plus reasoning_effort low/high/max (the service defaults
# to high when omitted; this application defaults to max).  The generic
# levels remain in this module for the dormant protocol
# adapters/unit tests, but the app exposes and persists only these canonical
# values for DeepSeek.
DEEPSEEK_REASONING_MODES: tuple[str, ...] = ("off", "low", "high", "max")
_DEEPSEEK_MODE_ALIASES: dict[str, str] = {
    "auto": "off",
    "minimal": "low",
    "low": "low",
    "medium": "high",
    "high": "high",
    "xhigh": "high",
    "max": "max",
    "off": "off",
}

# These are only fallbacks for providers whose wire interface documents a
# token budget instead of a common named effort ladder.  An explicit
# reasoning_budget_tokens always wins.  The values are deliberately
# conservative enough to fit the provider limits documented in README.
_BUDGET_LEVELS: dict[str, int] = {
    "minimal": 512,
    "low": 1024,
    "medium": 4096,
    "high": 8192,
    "xhigh": 16384,
    "max": 32768,
}
_ANTHROPIC_LEGACY_BUDGETS: dict[str, int] = {
    "minimal": 1024,
    "low": 1024,
    "medium": 4096,
    "high": 6144,
    "xhigh": 7168,
    "max": 8191,
}
_GEMINI_BUDGETS: dict[str, int] = {
    "minimal": 512,
    "low": 1024,
    "medium": 4096,
    "high": 8192,
    "xhigh": 16384,
    "max": 24576,
}


class ReasoningConfigError(ValueError):
    """The selected mode cannot be represented for this provider/model."""


@dataclass(frozen=True)
class ReasoningDecision:
    """Concrete request additions for one API call.

    ``fields`` are merged at the top level of the request body (Chat,
    Responses, Anthropic) and ``generation_config`` is merged into Gemini's
    ``generationConfig``.  Nothing here ever contains credentials.
    """

    requested_mode: str
    effective: str = ""
    fields: dict[str, Any] = field(default_factory=dict)
    generation_config: dict[str, Any] = field(default_factory=dict)
    omit_temperature: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_mode": self.requested_mode,
            "effective": self.effective,
            "fields": self.fields,
            "generation_config": self.generation_config,
            "omit_temperature": self.omit_temperature,
            "note": self.note,
        }


def normalize_reasoning_mode(
    value: object,
    *,
    allow_inherit: bool = False,
    default: str = DEFAULT_REASONING_MODE,
) -> str:
    text = str(value or "").strip().lower()
    text = _ALIASES.get(text, text)
    if allow_inherit and text == INHERIT_REASONING_MODE:
        return text
    if text in REASONING_MODES:
        return text
    return default


def normalize_reasoning_budget_tokens(value: object) -> int:
    try:
        numeric = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return min(REASONING_BUDGET_MAX, max(0, numeric))


def normalize_deepseek_reasoning_mode(
    value: object,
    *,
    allow_inherit: bool = False,
    default: str = DEFAULT_REASONING_MODE,
) -> str:
    """Map legacy/generic levels to the canonical DeepSeek-only setting."""

    text = str(value or "").strip().lower()
    if allow_inherit and text == INHERIT_REASONING_MODE:
        return INHERIT_REASONING_MODE
    mapped = _DEEPSEEK_MODE_ALIASES.get(_ALIASES.get(text, text))
    if mapped:
        return mapped
    return default


def reasoning_mode_payload(*, include_inherit: bool = False) -> list[dict[str, str]]:
    modes = (
        (INHERIT_REASONING_MODE, *DEEPSEEK_REASONING_MODES)
        if include_inherit
        else DEEPSEEK_REASONING_MODES
    )
    labels = {
        "off": "关闭思考",
        "low": "低（low）",
        "high": "高（high）",
        "max": "最高（max，默认）",
        INHERIT_REASONING_MODE: REASONING_LABELS[INHERIT_REASONING_MODE],
    }
    return [{"id": mode, "label": labels[mode]} for mode in modes]


def _decision(
    requested_mode: str,
    *,
    effective: str = "",
    fields: dict[str, Any] | None = None,
    generation_config: dict[str, Any] | None = None,
    omit_temperature: bool = False,
    note: str = "",
) -> ReasoningDecision:
    return ReasoningDecision(
        requested_mode=requested_mode,
        effective=effective or requested_mode,
        fields=fields or {},
        generation_config=generation_config or {},
        omit_temperature=omit_temperature,
        note=note,
    )


def _deepseek_level(mode: str) -> str:
    # DeepSeek accepts low/high/max; documented compatibility aliases exist,
    # but sending canonical values keeps reports unambiguous.
    return {
        "minimal": "low",
        "low": "low",
        "medium": "high",
        "high": "high",
        "xhigh": "high",
        "max": "max",
    }.get(mode, "high")


def _deepseek(mode: str, protocol: str, requested_mode: str) -> ReasoningDecision | None:
    off = mode == "off"
    if protocol == PROTOCOL_OPENAI_CHAT:
        if off:
            return _decision(requested_mode, effective="off", fields={"thinking": {"type": "disabled"}})
        level = _deepseek_level(mode)
        return _decision(
            requested_mode,
            effective=level,
            fields={"thinking": {"type": "enabled"}, "reasoning_effort": level},
            omit_temperature=True,
        )
    if protocol == PROTOCOL_OPENAI_RESPONSES:
        level = "none" if off else _deepseek_level(mode)
        return _decision(
            requested_mode,
            effective="off" if off else level,
            fields={"reasoning": {"effort": level}},
            omit_temperature=not off,
        )
    if protocol == PROTOCOL_ANTHROPIC_MESSAGES:
        if off:
            return _decision(requested_mode, effective="off", fields={"thinking": {"type": "disabled"}})
        level = _deepseek_level(mode)
        return _decision(
            requested_mode,
            effective=level,
            fields={
                "thinking": {"type": "enabled"},
                "output_config": {"effort": level},
            },
            omit_temperature=True,
        )
    return None


def _openrouter(mode: str, budget_tokens: int, requested_mode: str) -> ReasoningDecision:
    if mode == "off":
        return _decision(
            requested_mode,
            effective="off",
            fields={"reasoning": {"enabled": False}},
        )
    if budget_tokens > 0:
        return _decision(
            requested_mode,
            effective=f"max_tokens={budget_tokens}",
            fields={"reasoning": {"max_tokens": budget_tokens}},
        )
    return _decision(
        requested_mode,
        effective=mode,
        fields={"reasoning": {"effort": mode}},
    )


def _openai_style_effort(mode: str) -> str:
    return "none" if mode == "off" else mode


def _ollama_effort(mode: str) -> str:
    return {
        "off": "none",
        "minimal": "low",
        "low": "low",
        "medium": "medium",
        "high": "high",
        "xhigh": "max",
        "max": "max",
    }.get(mode, mode)


def _siliconflow(mode: str, budget_tokens: int, requested_mode: str) -> ReasoningDecision:
    if mode == "off":
        return _decision(requested_mode, effective="off", fields={"enable_thinking": False})
    budget = budget_tokens or _BUDGET_LEVELS.get(mode, 4096)
    if budget_tokens > 0 and not (128 <= budget <= 32768):
        raise ReasoningConfigError("SiliconFlow 的思考预算必须在 128–32768 tokens 之间。")
    budget = min(32768, max(128, budget))
    return _decision(
        requested_mode,
        effective=f"thinking_budget={budget}",
        fields={"enable_thinking": True, "thinking_budget": budget},
    )


def _dashscope(mode: str, budget_tokens: int, requested_mode: str) -> ReasoningDecision:
    if mode == "off":
        return _decision(
            requested_mode,
            effective="off",
            fields={"enable_thinking": False},
        )
    budget = budget_tokens or _BUDGET_LEVELS.get(mode, 4096)
    # DashScope accepts a positive budget for the hybrid Qwen/DeepSeek/Kimi/
    # GLM families.  It does not accept thinking_budget=0; disabling is done
    # with enable_thinking=false above instead.
    budget = max(1, min(REASONING_BUDGET_MAX, int(budget)))
    return _decision(
        requested_mode,
        effective=f"thinking_budget={budget}",
        fields={"enable_thinking": True, "thinking_budget": budget},
        omit_temperature=True,
    )


def _moonshot(model: str, mode: str, requested_mode: str) -> ReasoningDecision:
    lower = model.casefold()
    if "kimi-k3" in lower:
        if mode == "off":
            raise ReasoningConfigError(
                "Kimi K3 始终开启思考，不能设为关闭；请选择 low/high/max 或 auto。"
            )
        level = {
            "minimal": "low",
            "low": "low",
            "medium": "high",
            "high": "high",
            "xhigh": "max",
            "max": "max",
        }.get(mode, "high")
        return _decision(
            requested_mode,
            effective=level,
            fields={"reasoning_effort": level},
            omit_temperature=True,
            note="K3 不支持 thinking 字段，仅用顶层 reasoning_effort（low/high/max）。",
        )
    if "kimi-k2.7" in lower:
        if mode == "off":
            raise ReasoningConfigError(
                "Kimi K2.7 Code 始终开启并保留思考，不能关闭或调节强度；请选择 auto 或更换模型。"
            )
        return _decision(
            requested_mode,
            effective="enabled",
            fields={"thinking": {"type": "enabled"}},
            omit_temperature=True,
            note="K2.7 Code 仅支持 thinking.type=enabled，不提供 effort 档位。",
        )
    if "kimi-k2.6" in lower:
        enabled = mode != "off"
        return _decision(
            requested_mode,
            effective="enabled" if enabled else "off",
            fields={"thinking": {"type": "enabled" if enabled else "disabled"}},
            omit_temperature=True,
            note="K2.6 目前只提供 thinking 开关，不提供 reasoning_effort。",
        )
    enabled = mode != "off"
    return _decision(
        requested_mode,
        effective="enabled" if enabled else "off",
        fields={"thinking": {"type": "enabled" if enabled else "disabled"}},
        note="未识别的 Kimi/Moonshot 模型按兼容 thinking.type 开关发送；模型不支持时服务端会报错。",
    )


_GLM_RE = re.compile(r"glm-(\d+)(?:[.\-](\d+))?", re.IGNORECASE)


def _glm_version(model: str) -> tuple[int, int] | None:
    match = _GLM_RE.search(model)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2) or 0)


def _zhipu(model: str, mode: str, requested_mode: str) -> ReasoningDecision:
    version = _glm_version(model)
    if mode == "off":
        if version is not None and version >= (5, 3):
            raise ReasoningConfigError(
                f"{model} 不再支持关闭思考（thinking.type=disabled 会报错）；请选择 low/high/max 或 auto。"
            )
        return _decision(requested_mode, effective="off", fields={"thinking": {"type": "disabled"}})
    if version is not None and version < (4, 5):
        raise ReasoningConfigError(
            f"智谱 {model} 不支持思考模式（官方支持 GLM-4.5 及以上）；请选择 auto 或更换模型。"
        )
    if version is not None and version >= (5, 2):
        if version >= (5, 3):
            effort = {
                "minimal": "low",
                "low": "low",
                "medium": "high",
                "high": "high",
                "xhigh": "max",
                "max": "max",
            }.get(mode, "high")
        else:
            # GLM-5.2 accepts all named levels itself (with its own documented
            # mapping, e.g. low/medium -> high, xhigh -> max).
            effort = mode
        return _decision(
            requested_mode,
            effective=effort,
            fields={"thinking": {"type": "enabled"}, "reasoning_effort": effort},
        )
    return _decision(
        requested_mode,
        effective="enabled",
        fields={"thinking": {"type": "enabled"}},
        note="该 GLM 型号只提供 thinking 开关，没有可用的 reasoning_effort。",
    )


def _openai_chat_provider(provider: str, model: str, mode: str, budget_tokens: int, requested_mode: str) -> ReasoningDecision:
    if provider == "openrouter":
        return _openrouter(mode, budget_tokens, requested_mode)
    if provider == "siliconflow":
        return _siliconflow(mode, budget_tokens, requested_mode)
    if provider == "moonshot":
        return _moonshot(model, mode, requested_mode)
    if provider == "zhipu":
        return _zhipu(model, mode, requested_mode)
    if provider == "dashscope":
        return _dashscope(mode, budget_tokens, requested_mode)
    if provider == "ollama":
        effort = _ollama_effort(mode)
        return _decision(
            requested_mode,
            effective=effort,
            fields={"reasoning_effort": effort},
        )
    effort = _openai_style_effort(mode)
    return _decision(
        requested_mode,
        effective=effort,
        fields={"reasoning_effort": effort},
        omit_temperature=mode != "off",
    )


def _openai_responses_provider(provider: str, mode: str, budget_tokens: int, requested_mode: str) -> ReasoningDecision:
    if provider == "openrouter":
        return _openrouter(mode, budget_tokens, requested_mode)
    effort = _ollama_effort(mode) if provider == "ollama" else _openai_style_effort(mode)
    return _decision(
        requested_mode,
        effective=effort,
        fields={"reasoning": {"effort": effort}},
        omit_temperature=mode != "off",
    )


def _claude_is_adaptive(model: str) -> bool:
    lowered = model.casefold()
    match = re.search(r"claude-(?:opus|sonnet|haiku)-(\d+)(?:[.\-](\d+))?", lowered)
    if not match:
        # Unknown Anthropic-compatible models (or custom aliases) use the
        # current adaptive API; the API returns a clear error if it is older.
        return True
    major = int(match.group(1))
    minor = int(match.group(2) or 0)
    return major > 4 or (major == 4 and minor >= 6)


def _anthropic(
    model: str,
    mode: str,
    budget_tokens: int,
    requested_mode: str,
    max_output_tokens: int,
) -> ReasoningDecision:
    if mode == "off":
        return _decision(requested_mode, effective="off", fields={"thinking": {"type": "disabled"}})
    if _claude_is_adaptive(model):
        effort = "low" if mode == "minimal" else mode
        return _decision(
            requested_mode,
            effective=effort,
            fields={
                "thinking": {"type": "adaptive"},
                "output_config": {"effort": effort},
            },
            omit_temperature=True,
            note="Adaptive thinking 由 output_config.effort 控制；budget_tokens 不适用。",
        )
    hard_limit = max(1, int(max_output_tokens) - 1)
    if budget_tokens > 0:
        budget = budget_tokens
        if budget < 1024:
            raise ReasoningConfigError("Anthropic 旧式思考预算至少为 1024 tokens。")
        if budget > hard_limit:
            raise ReasoningConfigError(
                f"思考预算 {budget} 必须小于最大输出 {max_output_tokens}；请增大最大输出或降低预算。"
            )
    else:
        budget = min(_ANTHROPIC_LEGACY_BUDGETS.get(mode, 4096), hard_limit)
        if budget < 1024:
            raise ReasoningConfigError(
                "该 Claude 型号的旧式思考至少需要 1024 tokens 预算；请把最大输出调高到 1025 以上。"
            )
    return _decision(
        requested_mode,
        effective=f"budget_tokens={budget}",
        fields={"thinking": {"type": "enabled", "budget_tokens": budget}},
        omit_temperature=True,
        note="旧式 Claude 以 thinking.budget_tokens 控制强度；思考 token 计入 max_tokens。",
    )


def _gemini_major(model: str) -> int:
    match = re.search(r"gemini-([0-9]+)", model.casefold())
    return int(match.group(1)) if match else 0


def _gemini(
    model: str,
    mode: str,
    budget_tokens: int,
    requested_mode: str,
) -> ReasoningDecision:
    lower = model.casefold()
    major = _gemini_major(lower)
    if major >= 3:
        if mode == "off":
            raise ReasoningConfigError(
                "Gemini 3 及以上模型始终开启思考，不能关闭；请选择 minimal/low/medium/high 或 auto。"
            )
        effort = "high" if mode in {"xhigh", "max"} else mode
        return _decision(
            requested_mode,
            effective=effort,
            generation_config={"thinkingConfig": {"thinkingLevel": effort}},
            note="Gemini 3+ 使用 thinkingLevel；具体模型可用档位不同，服务端拒绝时请改选。",
        )
    if mode == "off":
        if "pro" in lower:
            raise ReasoningConfigError(
                "Gemini 2.5 Pro 不能关闭思考；请选择 low/medium/high 或 auto。"
            )
        return _decision(
            requested_mode,
            effective="off",
            generation_config={"thinkingConfig": {"thinkingBudget": 0}},
        )
    if "flash-lite" in lower:
        low, high = 512, 24576
    elif "pro" in lower:
        low, high = 128, 32768
    else:
        low, high = 1, 24576
    requested_budget = budget_tokens > 0
    budget = budget_tokens or _GEMINI_BUDGETS.get(mode, 4096)
    if requested_budget and not (low <= budget <= high):
        raise ReasoningConfigError(
            f"{model} 的思考预算必须在 {low}–{high} tokens 之间（当前 {budget}）。"
        )
    budget = min(high, max(low, budget))
    return _decision(
        requested_mode,
        effective=f"thinkingBudget={budget}",
        generation_config={"thinkingConfig": {"thinkingBudget": budget}},
        note="Gemini 2.5 使用 generationConfig.thinkingConfig.thinkingBudget；0 仅用于可关闭的型号。",
    )


def build_reasoning_decision(
    *,
    provider: str,
    protocol: str,
    model: str,
    mode: str = DEFAULT_REASONING_MODE,
    budget_tokens: int | None = 0,
    max_output_tokens: int = 8192,
) -> ReasoningDecision:
    """Translate a UI/config reasoning mode to concrete request fields.

    Raises :class:`ReasoningConfigError` for requests that are explicitly
    impossible for the selected model family (for example disabling thinking
    on Gemini 2.5 Pro or Kimi K3).  Unsupported values that only the service
    can decide are left to its normal HTTP 400 error, which the API client
    reports with an actionable hint.
    """

    provider_id = normalize_provider(provider)
    protocol_id = normalize_protocol(protocol, provider_id)
    requested_mode = normalize_reasoning_mode(mode)
    budget = normalize_reasoning_budget_tokens(budget_tokens)

    if requested_mode == "auto":
        if provider_id == "deepseek":
            decision = _deepseek("off", protocol_id, requested_mode)
            if decision is not None:
                return ReasoningDecision(
                    requested_mode=decision.requested_mode,
                    effective=decision.effective,
                    fields=decision.fields,
                    generation_config=decision.generation_config,
                    omit_temperature=decision.omit_temperature,
                    note="自动模式保持原有行为：DeepSeek 显式关闭思考。",
                )
        return _decision(requested_mode, effective="auto", note="不发送推理字段，由服务或模型决定默认行为。")

    if provider_id == "deepseek":
        decision = _deepseek(requested_mode, protocol_id, requested_mode)
        if decision is not None:
            return decision

    if protocol_id == PROTOCOL_OPENAI_CHAT:
        return _openai_chat_provider(provider_id, model, requested_mode, budget, requested_mode)
    if protocol_id == PROTOCOL_OPENAI_RESPONSES:
        return _openai_responses_provider(provider_id, requested_mode, budget, requested_mode)
    if protocol_id == PROTOCOL_ANTHROPIC_MESSAGES:
        return _anthropic(
            model, requested_mode, budget, requested_mode, int(max_output_tokens or 8192)
        )
    if protocol_id == PROTOCOL_GOOGLE_GEMINI:
        return _gemini(model, requested_mode, budget, requested_mode)
    raise ReasoningConfigError(f"不支持的 API 推理协议：{protocol_id}")


def describe_reasoning(
    *,
    provider: str,
    protocol: str,
    model: str,
    mode: str = DEFAULT_REASONING_MODE,
    budget_tokens: int | None = 0,
    max_output_tokens: int = 8192,
) -> dict[str, Any]:
    """Return a JSON-safe report of the requested and concrete wire settings."""

    requested_mode = normalize_reasoning_mode(mode)
    budget = normalize_reasoning_budget_tokens(budget_tokens)
    try:
        decision = build_reasoning_decision(
            provider=provider,
            protocol=protocol,
            model=model,
            mode=requested_mode,
            budget_tokens=budget,
            max_output_tokens=max_output_tokens,
        )
    except ReasoningConfigError as exc:
        return {
            "requested_mode": requested_mode,
            "budget_tokens": budget,
            "effective": "invalid",
            "error": str(exc),
        }
    return {
        "requested_mode": requested_mode,
        "budget_tokens": budget,
        **decision.to_dict(),
    }
