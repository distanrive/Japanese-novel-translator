"""Static catalogue of translation-API providers and wire protocols.

Nothing in this module touches the network or stores secrets.  It is the
single source of truth for provider defaults shared by config normalization,
the API client, the CLI and the Godot backend/UI.
"""

from __future__ import annotations

from dataclasses import dataclass

PROTOCOL_OPENAI_CHAT = "openai_chat"
PROTOCOL_OPENAI_RESPONSES = "openai_responses"
PROTOCOL_ANTHROPIC_MESSAGES = "anthropic_messages"
PROTOCOL_GOOGLE_GEMINI = "google_gemini"

DEFAULT_PROVIDER = "deepseek"
DEFAULT_PROTOCOL = PROTOCOL_OPENAI_CHAT
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"

# Ordered: this is also the order shown in the configuration dropdown.
PROTOCOL_LABELS: dict[str, str] = {
    PROTOCOL_OPENAI_CHAT: "OpenAI Chat Completions",
    PROTOCOL_OPENAI_RESPONSES: "OpenAI Responses",
    PROTOCOL_ANTHROPIC_MESSAGES: "Anthropic Messages",
    PROTOCOL_GOOGLE_GEMINI: "Google Gemini",
}

# 1.6.0 temporarily pauses support for every non-DeepSeek model.  The other
# provider/protocol definitions stay in this module as dormant implementation
# detail for a possible later re-enable, but they are not exposed as choices
# and config.normalize() can no longer select them.
ENABLED_PROVIDER_IDS: tuple[str, ...] = ("deepseek",)
ENABLED_PROTOCOL_IDS: tuple[str, ...] = (PROTOCOL_OPENAI_CHAT,)
DEEPSEEK_MODELS: tuple[str, ...] = ("deepseek-flash", "deepseek-v4-pro")
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
# Account-level request concurrency upper bounds used by the application-side
# total limiter.  These are deliberately below the documented account limits
# to leave headroom; the application default is much lower still.
DEEPSEEK_MODEL_MAX_CONCURRENCY: dict[str, int] = {
    "deepseek-flash": 2000,
    "deepseek-v4-pro": 400,
}
DEFAULT_MAX_TOTAL_CONCURRENCY = 256


def model_max_total_concurrency(model: str) -> int:
    """Return the allowed total request-concurrency maximum for a model."""

    return DEEPSEEK_MODEL_MAX_CONCURRENCY.get(
        str(model or "").strip(),
        DEEPSEEK_MODEL_MAX_CONCURRENCY[DEFAULT_MODEL],
    )


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    protocol: str
    base_url: str
    default_model: str
    models: tuple[str, ...] = ()
    env_vars: tuple[str, ...] = ()
    docs_url: str = ""
    requires_api_key: bool = True


PROVIDERS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        id="deepseek",
        label="DeepSeek",
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url="https://api.deepseek.com",
        default_model="deepseek-flash",
        models=("deepseek-flash", "deepseek-v4-pro"),
        env_vars=("DEEPSEEK_API_KEY",),
        docs_url="https://api-docs.deepseek.com",
    ),
    ProviderSpec(
        id="openai",
        label="OpenAI",
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        models=("gpt-4o-mini", "gpt-4.1-mini"),
        env_vars=("OPENAI_API_KEY",),
        docs_url="https://platform.openai.com/docs",
    ),
    ProviderSpec(
        id="anthropic",
        label="Anthropic Claude",
        protocol=PROTOCOL_ANTHROPIC_MESSAGES,
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-5",
        models=("claude-sonnet-4-5", "claude-haiku-4-5"),
        env_vars=("ANTHROPIC_API_KEY",),
        docs_url="https://docs.anthropic.com",
    ),
    ProviderSpec(
        id="google",
        label="Google Gemini",
        protocol=PROTOCOL_GOOGLE_GEMINI,
        base_url="https://generativelanguage.googleapis.com/v1beta",
        default_model="gemini-2.5-flash",
        models=("gemini-2.5-flash", "gemini-2.5-pro"),
        env_vars=("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        docs_url="https://ai.google.dev/gemini-api/docs",
    ),
    ProviderSpec(
        id="openrouter",
        label="OpenRouter",
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url="https://openrouter.ai/api/v1",
        default_model="openai/gpt-4o-mini",
        models=("openai/gpt-4o-mini", "anthropic/claude-3.5-haiku"),
        env_vars=("OPENROUTER_API_KEY",),
        docs_url="https://openrouter.ai/docs",
    ),
    ProviderSpec(
        id="siliconflow",
        label="硅基流动 SiliconFlow",
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url="https://api.siliconflow.cn/v1",
        default_model="deepseek-ai/DeepSeek-V3",
        models=("deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct"),
        env_vars=("SILICONFLOW_API_KEY",),
        docs_url="https://docs.siliconflow.cn",
    ),
    ProviderSpec(
        id="moonshot",
        label="Moonshot / Kimi",
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url="https://api.moonshot.cn/v1",
        default_model="moonshot-v1-8k",
        models=("moonshot-v1-8k", "moonshot-v1-32k"),
        env_vars=("MOONSHOT_API_KEY",),
        docs_url="https://platform.moonshot.cn/docs",
    ),
    ProviderSpec(
        id="zhipu",
        label="智谱 GLM",
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url="https://open.bigmodel.cn/api/paas/v4",
        default_model="glm-4-flash",
        models=("glm-4-flash", "glm-4-plus"),
        env_vars=("ZHIPUAI_API_KEY", "ZHIPU_API_KEY"),
        docs_url="https://docs.bigmodel.cn",
    ),
    ProviderSpec(
        id="dashscope",
        label="通义千问 DashScope",
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        models=("qwen-plus", "qwen-turbo", "qwen-max"),
        env_vars=("DASHSCOPE_API_KEY",),
        docs_url="https://help.aliyun.com/zh/model-studio/",
    ),
    ProviderSpec(
        id="ollama",
        label="Ollama（本地）",
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url="http://127.0.0.1:11434/v1",
        default_model="qwen2.5:7b",
        models=("qwen2.5:7b", "llama3.1:8b"),
        env_vars=(),
        docs_url="https://docs.ollama.com/api/openai-compatibility",
        requires_api_key=False,
    ),
    ProviderSpec(
        id="custom",
        label="自定义 / 兼容端点",
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url="",
        default_model="",
        models=(),
        env_vars=("NOVEL_TRANSLATOR_API_KEY",),
        requires_api_key=False,
    ),
)

PROVIDERS_BY_ID: dict[str, ProviderSpec] = {spec.id: spec for spec in PROVIDERS}
PROTOCOL_IDS: tuple[str, ...] = tuple(PROTOCOL_LABELS)
_CUSTOM_SPEC = PROVIDERS_BY_ID["custom"]


def normalize_provider(provider: object) -> str:
    """Unknown provider ids are treated as a custom endpoint."""

    value = str(provider or "").strip().lower()
    if value in PROVIDERS_BY_ID:
        return value
    return "custom"


def get_provider(provider: object) -> ProviderSpec:
    value = normalize_provider(provider)
    return PROVIDERS_BY_ID[value]


def normalize_protocol(protocol: object, provider: object = None) -> str:
    value = str(protocol or "").strip().lower()
    if value in PROTOCOL_LABELS:
        return value
    return get_provider(provider).protocol or DEFAULT_PROTOCOL


def provider_label(provider: object) -> str:
    return get_provider(provider).label


def provider_env_vars(provider: object) -> tuple[str, ...]:
    return get_provider(provider).env_vars


def provider_requires_api_key(provider: object) -> bool:
    return get_provider(provider).requires_api_key


def provider_payload() -> list[dict]:
    """JSON-serializable provider metadata for the GUI (never contains keys)."""

    payload: list[dict] = []
    for spec in PROVIDERS:
        if spec.id not in ENABLED_PROVIDER_IDS:
            continue
        payload.append(
            {
                "id": spec.id,
                "label": spec.label,
                "protocol": spec.protocol,
                "base_url": spec.base_url,
                "default_model": spec.default_model,
                "models": list(spec.models),
                "env_vars": list(spec.env_vars),
                "docs_url": spec.docs_url,
                "requires_api_key": spec.requires_api_key,
            }
        )
    return payload


def protocol_payload() -> list[dict]:
    return [
        {"id": key, "label": label}
        for key, label in PROTOCOL_LABELS.items()
        if key in ENABLED_PROTOCOL_IDS
    ]
