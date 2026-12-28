from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from novel_translator.api_client import ApiClient
from novel_translator.api_providers import (
    PROTOCOL_ANTHROPIC_MESSAGES,
    PROTOCOL_GOOGLE_GEMINI,
    PROTOCOL_OPENAI_CHAT,
    PROTOCOL_OPENAI_RESPONSES,
)
from novel_translator.config import AppConfig
from novel_translator.cache import TranslationCache
from novel_translator.document import Document, TextBlock
from novel_translator.errors import ApiError
from novel_translator.reasoning import (
    REASONING_MODES,
    ReasoningConfigError,
    build_reasoning_decision,
    normalize_reasoning_mode,
)
from novel_translator.translator import chunks_fingerprint
from novel_translator.translator import TranslationService
from novel_translator.reports import write_translation_reports
from tests.support import FakeTranslationClient
from tests.test_api_client import (
    ApiClientTestBase,
    SECRET,
    anthropic_payload,
    chat_payload,
    gemini_payload,
    responses_payload,
)


def decision(provider: str, protocol: str, model: str, mode: str, budget: int = 0):
    return build_reasoning_decision(
        provider=provider,
        protocol=protocol,
        model=model,
        mode=mode,
        budget_tokens=budget,
        max_output_tokens=8192,
    )


class ReasoningDefaultsTests(unittest.TestCase):
    def test_default_is_max_and_legacy_auto_shape_is_preserved(self) -> None:
        config = AppConfig().normalize()
        self.assertEqual(config.api.reasoning_mode, "max")
        self.assertEqual(config.api.reasoning_budget_tokens, 0)
        default = build_reasoning_decision(
            provider="deepseek",
            protocol=PROTOCOL_OPENAI_CHAT,
            model="deepseek-flash",
            max_output_tokens=config.api.max_output_tokens,
        )
        self.assertEqual(
            default.fields,
            {"thinking": {"type": "enabled"}, "reasoning_effort": "max"},
        )
        self.assertTrue(default.omit_temperature)
        self.assertEqual(
            decision("deepseek", PROTOCOL_OPENAI_CHAT, "deepseek-flash", "auto").fields,
            {"thinking": {"type": "disabled"}},
        )
        self.assertEqual(
            decision("deepseek", PROTOCOL_OPENAI_RESPONSES, "deepseek-flash", "auto").fields,
            {"reasoning": {"effort": "none"}},
        )
        self.assertEqual(
            decision("deepseek", PROTOCOL_ANTHROPIC_MESSAGES, "deepseek-flash", "auto").fields,
            {"thinking": {"type": "disabled"}},
        )
        for provider, protocol, model in (
            ("openai", PROTOCOL_OPENAI_CHAT, "gpt-5"),
            ("anthropic", PROTOCOL_ANTHROPIC_MESSAGES, "claude-sonnet-4-5"),
            ("google", PROTOCOL_GOOGLE_GEMINI, "gemini-2.5-flash"),
            ("openrouter", PROTOCOL_OPENAI_CHAT, "openai/gpt-5"),
        ):
            with self.subTest(provider=provider):
                selected = decision(provider, protocol, model, "auto")
                self.assertEqual(selected.fields, {})
                self.assertEqual(selected.generation_config, {})
                self.assertFalse(selected.omit_temperature)

    def test_mode_normalization_accepts_expected_aliases(self) -> None:
        self.assertEqual(normalize_reasoning_mode("NONE"), "off")
        self.assertEqual(normalize_reasoning_mode("default"), "max")
        self.assertEqual(normalize_reasoning_mode("inherit"), "max")
        self.assertEqual(
            normalize_reasoning_mode("auto", default="high"), "auto"
        )
        self.assertEqual(
            normalize_reasoning_mode("inherit", allow_inherit=True), "inherit"
        )
        for mode in REASONING_MODES:
            self.assertEqual(normalize_reasoning_mode(mode), mode)


class ReasoningMappingTests(unittest.TestCase):
    def test_deepseek_levels_protocols_and_off(self) -> None:
        expected_levels = {
            "minimal": "low",
            "low": "low",
            "medium": "high",
            "high": "high",
            "xhigh": "high",
            "max": "max",
        }
        for requested, actual in expected_levels.items():
            with self.subTest(mode=requested):
                chat = decision("deepseek", PROTOCOL_OPENAI_CHAT, "deepseek-flash", requested)
                self.assertEqual(chat.fields["thinking"], {"type": "enabled"})
                self.assertEqual(chat.fields["reasoning_effort"], actual)
                self.assertTrue(chat.omit_temperature)
                responses = decision(
                    "deepseek", PROTOCOL_OPENAI_RESPONSES, "deepseek-flash", requested
                )
                self.assertEqual(responses.fields, {"reasoning": {"effort": actual}})
                anthropic = decision(
                    "deepseek", PROTOCOL_ANTHROPIC_MESSAGES, "deepseek-flash", requested
                )
                self.assertEqual(anthropic.fields["thinking"], {"type": "enabled"})
                self.assertEqual(
                    anthropic.fields["output_config"], {"effort": actual}
                )
        self.assertEqual(
            decision("deepseek", PROTOCOL_OPENAI_CHAT, "deepseek-flash", "off").fields,
            {"thinking": {"type": "disabled"}},
        )
        self.assertEqual(
            decision("deepseek", PROTOCOL_OPENAI_RESPONSES, "deepseek-flash", "off").fields,
            {"reasoning": {"effort": "none"}},
        )

    def test_openai_chat_and_responses_fields(self) -> None:
        chat = decision("openai", PROTOCOL_OPENAI_CHAT, "gpt-5.1", "xhigh")
        self.assertEqual(chat.fields, {"reasoning_effort": "xhigh"})
        self.assertTrue(chat.omit_temperature)
        self.assertEqual(
            decision("openai", PROTOCOL_OPENAI_CHAT, "gpt-5.1", "off").fields,
            {"reasoning_effort": "none"},
        )
        responses = decision("openai", PROTOCOL_OPENAI_RESPONSES, "gpt-6", "high")
        self.assertEqual(responses.fields, {"reasoning": {"effort": "high"}})
        self.assertTrue(responses.omit_temperature)
        self.assertEqual(
            decision("openai", PROTOCOL_OPENAI_RESPONSES, "gpt-6", "off").fields,
            {"reasoning": {"effort": "none"}},
        )

    def test_anthropic_legacy_and_adaptive_fields(self) -> None:
        legacy = decision(
            "anthropic", PROTOCOL_ANTHROPIC_MESSAGES, "claude-sonnet-4-5", "high"
        )
        self.assertEqual(
            legacy.fields,
            {"thinking": {"type": "enabled", "budget_tokens": 6144}},
        )
        self.assertTrue(legacy.omit_temperature)
        explicit = decision(
            "anthropic",
            PROTOCOL_ANTHROPIC_MESSAGES,
            "claude-sonnet-4-5",
            "low",
            budget=2048,
        )
        self.assertEqual(explicit.fields["thinking"]["budget_tokens"], 2048)
        self.assertEqual(
            decision(
                "anthropic", PROTOCOL_ANTHROPIC_MESSAGES, "claude-sonnet-4-5", "off"
            ).fields,
            {"thinking": {"type": "disabled"}},
        )
        modern = decision(
            "anthropic", PROTOCOL_ANTHROPIC_MESSAGES, "claude-sonnet-4-6", "max"
        )
        self.assertEqual(
            modern.fields,
            {
                "thinking": {"type": "adaptive"},
                "output_config": {"effort": "max"},
            },
        )
        self.assertNotIn("budget_tokens", modern.fields["thinking"])
        with self.assertRaises(ReasoningConfigError):
            decision(
                "anthropic",
                PROTOCOL_ANTHROPIC_MESSAGES,
                "claude-sonnet-4-5",
                "high",
                budget=8192,
            )
        with self.assertRaises(ReasoningConfigError):
            decision(
                "anthropic",
                PROTOCOL_ANTHROPIC_MESSAGES,
                "claude-sonnet-4-5",
                "high",
                budget=1023,
            )

    def test_google_gemini_budget_and_level_families(self) -> None:
        flash = decision("google", PROTOCOL_GOOGLE_GEMINI, "gemini-2.5-flash", "high")
        self.assertEqual(
            flash.generation_config, {"thinkingConfig": {"thinkingBudget": 8192}}
        )
        off = decision("google", PROTOCOL_GOOGLE_GEMINI, "gemini-2.5-flash", "off")
        self.assertEqual(
            off.generation_config, {"thinkingConfig": {"thinkingBudget": 0}}
        )
        explicit = decision(
            "google", PROTOCOL_GOOGLE_GEMINI, "gemini-2.5-flash", "low", budget=4096
        )
        self.assertEqual(
            explicit.generation_config, {"thinkingConfig": {"thinkingBudget": 4096}}
        )
        with self.assertRaises(ReasoningConfigError):
            decision("google", PROTOCOL_GOOGLE_GEMINI, "gemini-2.5-pro", "off")
        with self.assertRaises(ReasoningConfigError):
            decision("google", PROTOCOL_GOOGLE_GEMINI, "gemini-2.5-flash", "low", budget=999999)
        modern = decision("google", PROTOCOL_GOOGLE_GEMINI, "gemini-3-flash-preview", "max")
        self.assertEqual(
            modern.generation_config, {"thinkingConfig": {"thinkingLevel": "high"}}
        )
        with self.assertRaises(ReasoningConfigError):
            decision("google", PROTOCOL_GOOGLE_GEMINI, "gemini-3-flash-preview", "off")

    def test_openrouter_siliconflow_dashscope_and_ollama_fields(self) -> None:
        self.assertEqual(
            decision("openrouter", PROTOCOL_OPENAI_CHAT, "openai/gpt-5", "high").fields,
            {"reasoning": {"effort": "high"}},
        )
        self.assertEqual(
            decision(
                "openrouter", PROTOCOL_OPENAI_RESPONSES, "openai/gpt-5", "off"
            ).fields,
            {"reasoning": {"enabled": False}},
        )
        self.assertEqual(
            decision(
                "openrouter", PROTOCOL_OPENAI_CHAT, "openai/gpt-5", "high", budget=2048
            ).fields,
            {"reasoning": {"max_tokens": 2048}},
        )
        self.assertEqual(
            decision("siliconflow", PROTOCOL_OPENAI_CHAT, "Qwen/Qwen3-32B", "off").fields,
            {"enable_thinking": False},
        )
        sf = decision("siliconflow", PROTOCOL_OPENAI_CHAT, "Qwen/Qwen3-32B", "high")
        self.assertEqual(sf.fields, {"enable_thinking": True, "thinking_budget": 8192})
        self.assertEqual(
            decision("dashscope", PROTOCOL_OPENAI_CHAT, "qwen-plus", "off").fields,
            {"enable_thinking": False},
        )
        ds = decision("dashscope", PROTOCOL_OPENAI_CHAT, "qwen-plus", "high")
        self.assertEqual(ds.fields, {"enable_thinking": True, "thinking_budget": 8192})
        self.assertTrue(ds.omit_temperature)
        self.assertEqual(
            decision("ollama", PROTOCOL_OPENAI_CHAT, "qwen3", "minimal").fields,
            {"reasoning_effort": "low"},
        )
        self.assertEqual(
            decision("ollama", PROTOCOL_OPENAI_CHAT, "qwen3", "xhigh").fields,
            {"reasoning_effort": "max"},
        )
        self.assertEqual(
            decision("ollama", PROTOCOL_OPENAI_CHAT, "qwen3", "off").fields,
            {"reasoning_effort": "none"},
        )

    def test_moonshot_and_zhipu_model_families(self) -> None:
        self.assertEqual(
            decision("moonshot", PROTOCOL_OPENAI_CHAT, "kimi-k3", "max").fields,
            {"reasoning_effort": "max"},
        )
        self.assertEqual(
            decision("moonshot", PROTOCOL_OPENAI_CHAT, "kimi-k3", "medium").fields,
            {"reasoning_effort": "high"},
        )
        self.assertEqual(
            decision("moonshot", PROTOCOL_OPENAI_CHAT, "kimi-k2.6", "off").fields,
            {"thinking": {"type": "disabled"}},
        )
        self.assertEqual(
            decision("moonshot", PROTOCOL_OPENAI_CHAT, "kimi-k2.6", "high").fields,
            {"thinking": {"type": "enabled"}},
        )
        self.assertEqual(
            decision("moonshot", PROTOCOL_OPENAI_CHAT, "kimi-k2.7-code", "low").fields,
            {"thinking": {"type": "enabled"}},
        )
        for model, mode in (("kimi-k3", "off"), ("kimi-k2.7-code", "off")):
            with self.subTest(model=model):
                with self.assertRaises(ReasoningConfigError):
                    decision("moonshot", PROTOCOL_OPENAI_CHAT, model, mode)
        glm52 = decision("zhipu", PROTOCOL_OPENAI_CHAT, "glm-5.2", "xhigh")
        self.assertEqual(
            glm52.fields,
            {"thinking": {"type": "enabled"}, "reasoning_effort": "xhigh"},
        )
        glm54 = decision("zhipu", PROTOCOL_OPENAI_CHAT, "glm-5.4", "medium")
        self.assertEqual(glm54.fields["reasoning_effort"], "high")
        with self.assertRaises(ReasoningConfigError):
            decision("zhipu", PROTOCOL_OPENAI_CHAT, "glm-5.4", "off")
        with self.assertRaises(ReasoningConfigError):
            decision("zhipu", PROTOCOL_OPENAI_CHAT, "glm-4-flash", "high")
        self.assertEqual(
            decision("zhipu", PROTOCOL_OPENAI_CHAT, "glm-4-flash", "off").fields,
            {"thinking": {"type": "disabled"}},
        )

    def test_custom_uses_protocol_native_shape(self) -> None:
        self.assertEqual(
            decision("custom", PROTOCOL_OPENAI_CHAT, "m", "medium").fields,
            {"reasoning_effort": "medium"},
        )
        self.assertEqual(
            decision("custom", PROTOCOL_OPENAI_RESPONSES, "m", "medium").fields,
            {"reasoning": {"effort": "medium"}},
        )
        self.assertIn(
            "thinking",
            decision("custom", PROTOCOL_ANTHROPIC_MESSAGES, "m", "medium").fields,
        )
        self.assertIn(
            "thinkingConfig",
            decision("custom", PROTOCOL_GOOGLE_GEMINI, "gemini-2.5-flash", "medium").generation_config,
        )


class ReasoningWireTests(ApiClientTestBase):
    def make_reasoning_client(self, **overrides) -> ApiClient:
        options = {
            "api_key": SECRET,
            "base_url": self.stub.base_url,
            "model": "gpt-5",
            "temperature": 0.35,
            "max_output_tokens": 2048,
            "timeout_seconds": 10,
            "retries": 0,
            "protocol": PROTOCOL_OPENAI_CHAT,
            "provider": "openai",
            "reasoning_mode": "high",
            "reasoning_budget_tokens": 0,
            "max_retry_wait_seconds": 60,
        }
        options.update(overrides)
        client = ApiClient(**options)
        self.addCleanup(client.close)
        return client

    def test_openai_chat_sends_reasoning_effort_and_omits_temperature(self) -> None:
        self.stub.queue(200, chat_payload())
        client = self.make_reasoning_client()
        self.assertEqual(client.complete("系统", "用户"), "[BLK:0]\n测试译文")
        body = self.stub.requests[-1]["body"]
        self.assertEqual(body["reasoning_effort"], "high")
        self.assertNotIn("temperature", body)

    def test_reasoning_fields_reach_all_protocol_request_shapes(self) -> None:
        cases = [
            (
                {"provider": "deepseek", "model": "deepseek-flash"},
                chat_payload(),
                lambda body: self.assertEqual(
                    body["thinking"], {"type": "enabled"}
                )
                or self.assertEqual(body["reasoning_effort"], "high")
                or self.assertNotIn("temperature", body),
            ),
            (
                {
                    "provider": "deepseek",
                    "protocol": PROTOCOL_OPENAI_RESPONSES,
                    "model": "deepseek-flash",
                },
                responses_payload(),
                lambda body: self.assertEqual(
                    body["reasoning"], {"effort": "high"}
                )
                or self.assertNotIn("temperature", body),
            ),
            (
                {
                    "provider": "anthropic",
                    "protocol": PROTOCOL_ANTHROPIC_MESSAGES,
                    "model": "claude-sonnet-4-6",
                },
                anthropic_payload(),
                lambda body: self.assertEqual(
                    body["thinking"], {"type": "adaptive"}
                )
                or self.assertEqual(
                    body["output_config"], {"effort": "high"}
                )
                or self.assertNotIn("temperature", body),
            ),
            (
                {
                    "provider": "google",
                    "protocol": PROTOCOL_GOOGLE_GEMINI,
                    "model": "gemini-2.5-flash",
                },
                gemini_payload(),
                lambda body: self.assertEqual(
                    body["generationConfig"]["thinkingConfig"],
                    {"thinkingBudget": 8192},
                ),
            ),
            (
                {
                    "provider": "openrouter",
                    "model": "openai/gpt-5",
                },
                chat_payload(),
                lambda body: self.assertEqual(
                    body["reasoning"], {"effort": "high"}
                ),
            ),
        ]
        for overrides, payload, check in cases:
            with self.subTest(overrides=overrides):
                self.stub.queue(200, payload)
                client = self.make_reasoning_client(**overrides)
                self.assertEqual(client.complete("系统", "用户"), "[BLK:0]\n测试译文")
                check(self.stub.requests[-1]["body"])

    def test_probe_uses_auto_shape_and_stays_tiny(self) -> None:
        self.stub.queue(200, chat_payload("OK"))
        client = self.make_reasoning_client(provider="deepseek", model="deepseek-flash")
        self.assertTrue(client.probe()["connected"])
        body = self.stub.requests[-1]["body"]
        self.assertLessEqual(body["max_tokens"], 32)
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["temperature"], 0.35)

    def test_impossible_reasoning_mode_fails_before_http(self) -> None:
        client = self.make_reasoning_client(
            provider="moonshot",
            model="kimi-k3",
            reasoning_mode="off",
        )
        with self.assertRaises(ApiError) as context:
            client.complete("系统", "用户")
        self.assertEqual(context.exception.kind, "bad_request")
        self.assertIn("思考模式", str(context.exception))
        self.assertEqual(self.stub.requests, [])
        self.assertEqual(client.calls, 0)

    def test_list_models_keeps_deepseek_effort_metadata(self) -> None:
        self.stub.queue(
            200,
            {
                "data": [
                    {
                        "id": "deepseek-flash",
                        "effort": {
                            "supported_levels": ["low", "high", "max"],
                            "default_level": "high",
                        },
                    }
                ]
            },
        )
        client = self.make_reasoning_client(
            provider="deepseek", model="deepseek-flash"
        )
        models = client.list_models()
        self.assertEqual(models[0]["reasoning_levels"], ["low", "high", "max"])
        self.assertEqual(models[0]["default_reasoning_level"], "high")


class ReasoningFingerprintTests(unittest.TestCase):
    def test_fingerprint_changes_with_mode_budget_and_payload(self) -> None:
        kwargs = {
            "model": "deepseek-flash",
            "base_url": "https://api.deepseek.com",
            "temperature": 0.35,
            "max_output_tokens": 8192,
        }
        base = chunks_fingerprint(
            ["日本語"], "", reasoning_mode="auto", **kwargs
        )
        # auto/0 is the legacy request shape and deliberately omitted from the hash.
        self.assertEqual(
            base,
            chunks_fingerprint(["日本語"], "", reasoning_mode="auto", **kwargs),
        )
        explicit = chunks_fingerprint(
            ["日本語"], "", **kwargs, reasoning_mode="high", reasoning_budget_tokens=0
        )
        self.assertNotEqual(base, explicit)
        self.assertNotEqual(
            explicit,
            chunks_fingerprint(
                ["日本語"], "", **kwargs, reasoning_mode="low", reasoning_budget_tokens=0
            ),
        )
        self.assertNotEqual(
            explicit,
            chunks_fingerprint(
                ["日本語"], "", **kwargs, reasoning_mode="high", reasoning_budget_tokens=1024
            ),
        )
        self.assertEqual(
            explicit,
            chunks_fingerprint(
                ["日本語"], "", **kwargs, reasoning_mode="high", reasoning_budget_tokens=0
            ),
        )

    def test_translation_cache_summary_and_report_record_reasoning(self) -> None:
        def make_doc() -> Document:
            return Document(
                items=[
                    TextBlock(
                        text="彼女は窓の外を見つめていた。雨はまだ降り続いている。",
                        block_id=0,
                    ),
                    TextBlock(
                        text="「今日はどこにも行けないね」と彼は静かに言った。",
                        block_id=1,
                    ),
                ]
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_path = root / "cache.sqlite3"
            config = AppConfig().normalize()
            config.api.reasoning_mode = "high"
            with TranslationCache(cache_path) as cache:
                first_client = FakeTranslationClient()
                first = TranslationService(first_client, config, cache).translate(make_doc())
                self.assertEqual(first.reasoning_mode, "high")
                self.assertEqual(first.reasoning_effective, "high")
                self.assertEqual(first.rows[0].reasoning_mode, "high")
                self.assertEqual(first.cache_hits, 0)
                second_client = FakeTranslationClient()
                second = TranslationService(second_client, config, cache).translate(make_doc())
                self.assertEqual(second.cache_hits, 1)
                self.assertEqual(second_client.calls, 0)

                config.api.reasoning_mode = "low"
                third_client = FakeTranslationClient()
                third = TranslationService(third_client, config, cache).translate(make_doc())
                self.assertEqual(third.cache_hits, 0)
                self.assertEqual(third_client.calls, 1)
                self.assertEqual(third.rows[0].reasoning_effective, "low")

            third.usage["prompt_cache_hit_tokens"] = 1234
            csv_path, md_path = write_translation_reports(root / "reports", third)
            csv_text = csv_path.read_text(encoding="utf-8-sig")
            self.assertIn("reasoning_mode", csv_text.splitlines()[0])
            self.assertIn("reasoning_effective", csv_text.splitlines()[0])
            self.assertIn("context_paragraphs", csv_text.splitlines()[0])
            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("思考模式：`low`", md_text)
            self.assertIn("实际：`low`", md_text)
            self.assertIn("上下文：前后各最多 100 个原文段落", md_text)
            self.assertIn("应用译文缓存命中分块", md_text)
            self.assertIn("供应商提示词前缀缓存命中 tokens：1234", md_text)
            self.assertIn("不是应用译文缓存", md_text)


if __name__ == "__main__":
    unittest.main()
