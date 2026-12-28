from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from novel_translator.api_providers import (
    PROTOCOL_ANTHROPIC_MESSAGES,
    PROTOCOL_GOOGLE_GEMINI,
    PROTOCOL_LABELS,
    PROTOCOL_OPENAI_CHAT,
    PROVIDERS,
    PROVIDERS_BY_ID,
    get_provider,
    normalize_protocol,
    normalize_provider,
    provider_payload,
    protocol_payload,
)
from novel_translator.config import (
    API_KEY_OVERRIDE_ENV,
    AppConfig,
    api_key_source,
    clear_stored_api_key,
    environment_api_key,
    has_stored_api_key,
    load_config,
    resolve_api_key,
    save_config,
    set_stored_api_key,
    stored_api_key,
    stored_api_key_status,
)

_ALL_ENV_NAMES = {name for spec in PROVIDERS for name in spec.env_vars} | {
    API_KEY_OVERRIDE_ENV
}


class FakeVault:
    """Deterministic stand-in for DPAPI that never stores plaintext in ciphertext."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def protect(self, value: str) -> str:
        token = "cipher-" + hashlib.sha256((value + "|salt").encode("utf-8")).hexdigest()
        self.values[token] = value
        return token

    def unprotect(self, token: str) -> str:
        if token not in self.values:
            raise ValueError("cannot decrypt test ciphertext")
        return self.values[token]


class ProviderCatalogueTests(unittest.TestCase):
    def test_catalogue_has_expected_providers_and_protocols(self) -> None:
        # 1.6.0 pauses non-DeepSeek support: only these choices are exposed.
        self.assertEqual([item["id"] for item in provider_payload()], ["deepseek"])
        self.assertEqual(
            [item["id"] for item in protocol_payload()], [PROTOCOL_OPENAI_CHAT]
        )
        self.assertIn("deepseek", PROVIDERS_BY_ID)
        for spec in PROVIDERS:
            self.assertIn(spec.protocol, PROTOCOL_LABELS)
            self.assertEqual(spec.id, spec.id.strip().lower())
        self.assertEqual(len(PROVIDERS), len(PROVIDERS_BY_ID))

    def test_deepseek_defaults_match_supplied_api_docs(self) -> None:
        spec = get_provider("deepseek")
        self.assertEqual(spec.protocol, PROTOCOL_OPENAI_CHAT)
        self.assertEqual(spec.base_url, "https://api.deepseek.com")
        self.assertEqual(spec.default_model, "deepseek-flash")
        self.assertIn("deepseek-v4-pro", spec.models)
        self.assertIn("DEEPSEEK_API_KEY", spec.env_vars)
        self.assertTrue(spec.requires_api_key)
        self.assertEqual(get_provider("ollama").requires_api_key, False)
        self.assertEqual(get_provider("anthropic").protocol, PROTOCOL_ANTHROPIC_MESSAGES)
        self.assertEqual(get_provider("google").protocol, PROTOCOL_GOOGLE_GEMINI)

    def test_normalize_helpers_and_payloads(self) -> None:
        self.assertEqual(normalize_provider("OPENAI"), "openai")
        self.assertEqual(normalize_provider("does-not-exist"), "custom")
        self.assertEqual(normalize_protocol("unknown", "anthropic"), PROTOCOL_ANTHROPIC_MESSAGES)
        self.assertEqual(normalize_protocol("", "deepseek"), PROTOCOL_OPENAI_CHAT)
        payload = provider_payload()
        self.assertTrue(all(isinstance(item, dict) for item in payload))
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["id"], "deepseek")
        self.assertEqual(
            payload[0]["models"], ["deepseek-flash", "deepseek-v4-pro"]
        )
        self.assertEqual(payload[0]["base_url"], "https://api.deepseek.com")
        self.assertEqual(payload[0]["protocol"], PROTOCOL_OPENAI_CHAT)
        self.assertNotIn("api_keys_encrypted", json.dumps(payload).lower())
        self.assertNotIn("encrypted", json.dumps(payload).lower())
        protocols = protocol_payload()
        self.assertEqual(protocols, [{"id": PROTOCOL_OPENAI_CHAT, "label": "OpenAI Chat Completions"}])
        self.assertTrue(all("id" in item and "label" in item for item in protocols))


class ConfigProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.vault = FakeVault()
        patchers = [
            mock.patch("novel_translator.config.protect_secret", self.vault.protect),
            mock.patch("novel_translator.config.unprotect_secret", self.vault.unprotect),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.env_patch = mock.patch.dict(
            os.environ,
            {name: "" for name in _ALL_ENV_NAMES},
            clear=False,
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def test_defaults_and_normalization(self) -> None:
        config = AppConfig().normalize()
        self.assertEqual(config.api.provider, "deepseek")
        self.assertEqual(config.api.protocol, PROTOCOL_OPENAI_CHAT)
        self.assertEqual(config.api.base_url, "https://api.deepseek.com")
        self.assertEqual(config.api.max_retry_wait_seconds, 60)

        config.api.provider = "anthropic"
        config.api.protocol = PROTOCOL_ANTHROPIC_MESSAGES
        config.api.base_url = ""
        config.api.model = ""
        config.api.max_retry_wait_seconds = 99999
        config.normalize()
        # Non-DeepSeek provider/protocol choices are reset to DeepSeek's
        # standard Chat Completions settings.
        self.assertEqual(config.api.provider, "deepseek")
        self.assertEqual(config.api.protocol, PROTOCOL_OPENAI_CHAT)
        self.assertEqual(config.api.base_url, "https://api.deepseek.com")
        self.assertEqual(config.api.model, "deepseek-flash")
        self.assertEqual(config.api.max_retry_wait_seconds, 3600)

        config.api.protocol = "nonsense"
        config.normalize()
        self.assertEqual(config.api.protocol, PROTOCOL_OPENAI_CHAT)
        config.api.provider = "unknown-provider"
        config.normalize()
        self.assertEqual(config.api.provider, "deepseek")
        config.api.max_retry_wait_seconds = -3
        config.normalize()
        self.assertEqual(config.api.max_retry_wait_seconds, 0)
        # Legacy/generic reasoning levels map to DeepSeek's documented set.
        config.api.reasoning_mode = "minimal"
        config.normalize()
        self.assertEqual(config.api.reasoning_mode, "low")
        config.api.reasoning_mode = "medium"
        config.normalize()
        self.assertEqual(config.api.reasoning_mode, "high")
        config.api.reasoning_mode = "auto"
        config.normalize()
        self.assertEqual(config.api.reasoning_mode, "off")
        config.api.reasoning_mode = "not-a-mode"
        config.normalize()
        self.assertEqual(config.api.reasoning_mode, "max")
        config.api.reasoning_budget_tokens = 4096
        config.normalize()
        self.assertEqual(config.api.reasoning_budget_tokens, 0)
        # An explicitly kept DeepSeek-compatible gateway URL is preserved.
        config.api.base_url = "http://127.0.0.1:9999/v1"
        config.api.model = "deepseek-v4-pro"
        config.normalize()
        self.assertEqual(config.api.base_url, "http://127.0.0.1:9999/v1")
        self.assertEqual(config.api.model, "deepseek-v4-pro")
        config.api.model = "gpt-4o-mini"
        config.normalize()
        self.assertEqual(config.api.model, "deepseek-flash")

    def test_roundtrip_keeps_deepseek_standard_and_no_plaintext_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            config = AppConfig()
            config.api.model = "deepseek-v4-pro"
            set_stored_api_key(config, "sk-deepseek-secret")
            save_config(config, path)
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("sk-deepseek-secret", raw)
            payload = json.loads(raw)
            self.assertEqual(payload["api"]["provider"], "deepseek")
            self.assertEqual(payload["api"]["protocol"], PROTOCOL_OPENAI_CHAT)
            self.assertEqual(payload["api"]["base_url"], "https://api.deepseek.com")
            self.assertTrue(payload["api"]["api_keys_encrypted"]["deepseek"])
            loaded = load_config(path)
            self.assertEqual(loaded.api.provider, "deepseek")
            self.assertEqual(loaded.api.model, "deepseek-v4-pro")
            self.assertEqual(stored_api_key(loaded), "sk-deepseek-secret")
            self.assertTrue(has_stored_api_key(loaded))
            self.assertTrue(stored_api_key_status(loaded)[1])

    def test_legacy_single_key_migrates_to_deepseek_without_loss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            payload = AppConfig().to_dict()
            payload["api"].pop("provider", None)
            payload["api"].pop("protocol", None)
            payload["api"].pop("max_retry_wait_seconds", None)
            payload["api"].pop("api_keys_encrypted", None)
            payload["api"]["api_key_encrypted"] = self.vault.protect("sk-legacy")
            path.write_text(json.dumps(payload), encoding="utf-8")
            loaded = load_config(path)
            self.assertEqual(loaded.api.provider, "deepseek")
            self.assertEqual(loaded.api.protocol, PROTOCOL_OPENAI_CHAT)
            self.assertEqual(stored_api_key(loaded), "sk-legacy")
            self.assertEqual(loaded.api.api_keys_encrypted["deepseek"], payload["api"]["api_key_encrypted"])
            save_config(loaded, path)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn("deepseek", saved["api"]["api_keys_encrypted"])
            self.assertNotIn("sk-legacy", path.read_text(encoding="utf-8"))

    def test_keys_are_isolated_per_provider(self) -> None:
        config = AppConfig().normalize()
        set_stored_api_key(config, "sk-deepseek")
        # Legacy ciphertexts for stopped providers are preserved but unused.
        config.api.api_keys_encrypted["openai"] = self.vault.protect("sk-openai")
        config.api.provider = "openai"
        config.api.protocol = "anthropic_messages"
        config.api.model = "gpt-4o-mini"
        config.normalize()
        self.assertEqual(stored_api_key(config), "sk-deepseek")
        self.assertEqual(stored_api_key(config, "openai"), "sk-openai")
        self.assertEqual(config.api.api_key_encrypted, config.api.api_keys_encrypted["deepseek"])
        self.assertEqual(config.api.provider, "deepseek")
        self.assertEqual(config.api.protocol, PROTOCOL_OPENAI_CHAT)
        clear_stored_api_key(config, provider="deepseek")
        self.assertFalse(has_stored_api_key(config, "deepseek"))
        self.assertEqual(stored_api_key(config, "openai"), "sk-openai")
        clear_stored_api_key(config, provider="openai")
        self.assertFalse(has_stored_api_key(config, "openai"))

    def test_provider_environment_precedence(self) -> None:
        config = AppConfig().normalize()
        set_stored_api_key(config, "sk-stored-deepseek")
        env = mock.patch.dict(
            os.environ,
            {
                "DEEPSEEK_API_KEY": "sk-env-deepseek",
                "OPENAI_API_KEY": "sk-env-openai",
                API_KEY_OVERRIDE_ENV: "",
            },
            clear=False,
        )
        with env:
            self.assertEqual(environment_api_key(), "sk-env-deepseek")
            self.assertEqual(environment_api_key("openai"), "sk-env-openai")
            self.assertEqual(resolve_api_key(config), "sk-env-deepseek")
            self.assertEqual(resolve_api_key(config, explicit="sk-explicit"), "sk-explicit")
            self.assertEqual(api_key_source(config), "env")
            with mock.patch.dict(os.environ, {API_KEY_OVERRIDE_ENV: "sk-worker-override"}):
                self.assertEqual(resolve_api_key(config), "sk-worker-override")
                self.assertEqual(resolve_api_key(config, explicit="sk-explicit"), "sk-explicit")
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "OPENAI_API_KEY": ""}):
            self.assertEqual(resolve_api_key(config), "sk-stored-deepseek")
            self.assertEqual(api_key_source(config), "stored")
        self.assertEqual(api_key_source(AppConfig().normalize()), "none")

    def test_clearing_non_current_provider_does_not_resurrect_from_mirror(self) -> None:
        config = AppConfig().normalize()
        set_stored_api_key(config, "sk-deepseek")
        set_stored_api_key(config, "sk-openai", provider="openai")
        # The active DeepSeek mirror is independent of legacy ciphertexts.
        self.assertEqual(stored_api_key(config, "deepseek"), "sk-deepseek")
        clear_stored_api_key(config, provider="openai")
        self.assertEqual(stored_api_key(config, "deepseek"), "sk-deepseek")
        self.assertFalse(has_stored_api_key(config, "openai"))
        config.normalize()
        self.assertFalse(has_stored_api_key(config, "openai"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(config, path)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["api"]["api_keys_encrypted"]["deepseek"], config.api.api_keys_encrypted["deepseek"])
            self.assertNotIn("openai", saved["api"]["api_keys_encrypted"])
            self.assertEqual(saved["api"]["api_key_encrypted"], saved["api"]["api_keys_encrypted"]["deepseek"])
            loaded = load_config(path)
            self.assertTrue(has_stored_api_key(loaded, "deepseek"))
            self.assertEqual(stored_api_key(loaded, "deepseek"), "sk-deepseek")
            self.assertFalse(has_stored_api_key(loaded, "openai"))


if __name__ == "__main__":
    unittest.main()
