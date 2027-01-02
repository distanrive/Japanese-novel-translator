from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from novel_translator.api_client import ApiClient
from novel_translator.config import AppConfig
from novel_translator.errors import ApiError
from novel_translator.glossary import GlossaryEntry, load_glossary
from novel_translator.glossary_generation import (
    ALLOWED_WIKIPEDIA_HOSTS,
    GlossaryGenerationError,
    compile_search_query,
    filter_wikipedia_results,
    generate_glossary,
    is_allowed_wikipedia_url,
    load_generation_prompt,
    merge_generated_glossary,
    normalize_wikipedia_url,
    parse_candidate_response,
    parse_glossary_response,
    parse_review_response,
    render_generation_review,
)
from novel_translator.pipeline import run_pipeline
from tests.http_stub import ApiStubServer
from tests.support import (
    FakeOcrEngine,
    FakeTranslationClient,
    default_test_config,
    log_collector,
    make_book_images,
    page_lines_for_book,
)


class FakeGlossaryClient:
    model_name = "deepseek-flash"
    base_url = "https://api.deepseek.com"

    def __init__(
        self,
        responses: list[str] | None = None,
        *,
        search_results: list[dict] | None = None,
        pages: dict[str, dict[str, str]] | None = None,
        search_error: Exception | None = None,
    ) -> None:
        self.responses = list(responses or [])
        self.search_results = list(search_results or [])
        self.pages = dict(pages or {})
        self.search_error = search_error
        self.complete_calls: list[tuple[str, str]] = []
        self.search_queries: list[str] = []
        self.fetched_urls: list[str] = []
        self.closed = False

    def complete(self, system_prompt: str, user_prompt: str, history=None) -> str:
        self.complete_calls.append((system_prompt, user_prompt))
        if not self.responses:
            raise AssertionError("unexpected extra glossary LLM call")
        return self.responses.pop(0)

    def search_web(self, query: str, *, count: int = 5, need_content: bool = False):
        self.search_queries.append(query)
        if self.search_error is not None:
            raise self.search_error
        assert count == 5
        assert need_content is True
        return [dict(item) for item in self.search_results]

    def fetch_url(self, url: str):
        self.fetched_urls.append(url)
        raise AssertionError("glossary generation must not call Fetch")

    def close(self) -> None:
        self.closed = True


def _candidate_response(*, source="アリス", aliases=None, work_hint="テスト作品") -> str:
    return json.dumps(
        {
            "work_hint": work_hint,
            "candidates": [
                {
                    "source": source,
                    "aliases": aliases or [],
                    "category": "Person",
                    "notes": "主人公",
                    "search_query": source,
                }
            ],
        },
        ensure_ascii=False,
    )


def _glossary_response(entries: list[dict]) -> str:
    return json.dumps({"entries": entries}, ensure_ascii=False)


def _entry(
    source="アリス",
    target="爱丽丝",
    *,
    aliases=None,
    evidence_urls=None,
    confidence="high",
    rationale="维基百科条目与本书语境一致。",
    category="Person",
    notes="主人公",
) -> dict:
    return {
        "source": source,
        "target": target,
        "aliases": aliases or [],
        "category": category,
        "notes": notes,
        "confidence": confidence,
        "evidence_urls": evidence_urls or [],
        "rationale": rationale,
    }


class PromptAndAllowlistTests(unittest.TestCase):
    def test_versioned_prompt_limits_queries_to_ja_zh_wikipedia(self) -> None:
        prompt = load_generation_prompt()
        self.assertEqual(prompt.version, "2026-12-27-v4")
        self.assertEqual(len(prompt.prompt_hash), 64)
        combined = "\n".join(
            [
                prompt.candidate_system,
                prompt.candidate_user,
                prompt.glossary_system,
                prompt.glossary_user,
                prompt.review_system,
                prompt.review_user,
            ]
        )
        self.assertIn("ja.wikipedia.org", combined)
        self.assertIn("zh.wikipedia.org", combined)
        self.assertIn("日文维基百科", combined)
        self.assertIn("中文维基百科", combined)
        self.assertIn("其它网站的结果已被丢弃", prompt.glossary_system)
        self.assertIn("本地解析的日文正文", prompt.glossary_system)
        self.assertIn("不要读取本地文件夹", prompt.glossary_system)
        self.assertIn("默认把简称/缩写/短称", prompt.glossary_system)
        self.assertIn("全称译名", prompt.glossary_system)
        self.assertIn("只有中文确实采用不同名称/译法", prompt.glossary_system)
        self.assertIn("默认把简称/缩写/短称", prompt.candidate_system)
        self.assertIn("只有中文确实采用不同名称/译法", prompt.candidate_system)
        self.assertIn("必须分别列为独立候选", prompt.candidate_system)
        self.assertIn("必须保留的作品信息", prompt.glossary_system)
        self.assertIn("主标题与副标题", prompt.glossary_system)
        self.assertIn("不得直接丢弃", prompt.glossary_system)
        self.assertIn("不要读取、列举或引用输入文件夹", prompt.candidate_system)
        self.assertIn("语境术语", prompt.candidate_system)
        self.assertIn("候选最多 60 条", prompt.candidate_system)
        self.assertIn("不能只删括号", prompt.review_system)
        self.assertIn("中文读者能否直接理解", prompt.review_system)
        self.assertIn("代入测试", prompt.review_system)
        self.assertIn("作品主标题/副标题/卷名", prompt.review_system)
        self.assertIn("{{SOURCE_TEXT}}", prompt.candidate_user)
        self.assertIn("{{WIKI_PAGES}}", prompt.glossary_user)
        self.assertIn("{{BOOK_HINT}}", prompt.glossary_user)
        self.assertIn("{{ENTRIES}}", prompt.review_user)
        self.assertIn("{{BOOK_HINT}}", prompt.review_user)
        self.assertEqual(tuple(ALLOWED_WIKIPEDIA_HOSTS), ("ja.wikipedia.org", "zh.wikipedia.org"))

    def test_search_query_is_code_owned_site_filter_only(self) -> None:
        query = compile_search_query(
            'アリス" -site:ja.wikipedia.org site:evil.example', "テスト作品 site:evil.example"
        )
        self.assertTrue(query.endswith("site:ja.wikipedia.org OR site:zh.wikipedia.org"))
        self.assertNotIn("evil.example", query)
        self.assertNotIn("-site:", query)
        self.assertIn('"テスト作品"', query)
        # A work hint left empty still gets the code-owned site filter.
        self.assertEqual(
            compile_search_query("アリス"),
            '"アリス" site:ja.wikipedia.org OR site:zh.wikipedia.org',
        )

    def test_url_allowlist_and_result_filter(self) -> None:
        allowed = [
            "https://ja.wikipedia.org/wiki/アリス",
            "https://zh.wikipedia.org/wiki/爱丽丝",
            "https://ja.wikipedia.org:443/wiki/x",
        ]
        rejected = [
            "http://ja.wikipedia.org/wiki/アリス",
            "https://en.wikipedia.org/wiki/Alice",
            "https://ja.wikipedia.org.evil.example/wiki/x",
            "https://user:pass@ja.wikipedia.org/wiki/x",
            "https://ja.wikipedia.org:8443/wiki/x",
            "https://ja.wikipedia.org/",
            "javascript:alert(1)",
            "",
        ]
        for url in allowed:
            self.assertTrue(is_allowed_wikipedia_url(url), url)
        for url in rejected:
            self.assertFalse(is_allowed_wikipedia_url(url), url)
        results = [
            {"url": allowed[0], "title": "ja"},
            {"url": rejected[2], "title": "evil"},
            {"url": allowed[1], "title": "zh"},
            "not-a-dict",
        ]
        filtered, dropped = filter_wikipedia_results(results)
        self.assertEqual([item["url"] for item in filtered], [allowed[0], allowed[1]])
        self.assertEqual(dropped, 2)

    def test_search_result_fragments_are_removed_before_allowlist(self) -> None:
        canonical = "https://ja.wikipedia.org/wiki/アリス"
        self.assertTrue(is_allowed_wikipedia_url(canonical + "#1"))
        self.assertEqual(normalize_wikipedia_url(canonical + "#12"), canonical)
        self.assertEqual(normalize_wikipedia_url(canonical), canonical)
        filtered, dropped = filter_wikipedia_results(
            [
                {"url": canonical + "#1", "title": "ja"},
                {"url": canonical + "#2", "title": "dup"},
            ]
        )
        self.assertEqual([item["url"] for item in filtered], [canonical, canonical])
        self.assertEqual(dropped, 0)

    def test_candidate_and_glossary_response_validation(self) -> None:
        text = "アリスは主人公だ。アリスちゃんと呼ばれる。"
        hint, candidates, warnings = parse_candidate_response(
            _candidate_response(aliases=["アリスちゃん", "存在しない別名"]),
            source_text=text,
        )
        self.assertEqual(hint, "テスト作品")
        self.assertEqual(candidates[0]["source"], "アリス")
        self.assertEqual(candidates[0]["aliases"], ["アリスちゃん"])
        self.assertEqual(warnings, [])
        with self.assertRaises(GlossaryGenerationError):
            parse_candidate_response("not json", source_text=text)

        evidence = {"https://ja.wikipedia.org/wiki/アリス"}
        entries, records, warnings = parse_glossary_response(
            _glossary_response(
                [
                    _entry(
                        evidence_urls=["https://ja.wikipedia.org/wiki/アリス", "https://evil.example/x"],
                    ),
                    _entry(source="本文にない", target="不存在"),
                    _entry(source="アリス", target="重复"),
                    _entry(
                        source="アリスちゃん",
                        target="小爱丽丝",
                        evidence_urls=["https://evil.example/x"],
                        confidence="high",
                    ),
                ]
            ),
            source_text=text,
            evidence_urls=evidence,
            content_urls=evidence,
        )
        self.assertEqual([entry.source for entry in entries], ["アリス", "アリスちゃん"])
        self.assertEqual(records[0]["evidence_urls"], ["https://ja.wikipedia.org/wiki/アリス"])
        self.assertEqual(records[0]["basis"], "wikipedia")
        self.assertEqual(records[0]["evidence_level"], "search_content")
        self.assertEqual(records[1]["basis"], "inferred")
        self.assertEqual(records[1]["evidence_level"], "inferred")
        self.assertEqual(records[1]["confidence"], "medium")
        self.assertEqual(records[1]["evidence_urls"], [])
        self.assertEqual(entries[0].basis, "search_content")
        self.assertEqual(entries[0].confidence, "high")
        self.assertTrue(any("未出现在解析正文" in warning for warning in warnings))
        self.assertTrue(any("未提供的链接" in warning for warning in warnings))
        self.assertTrue(any("重复" in warning for warning in warnings))
        self.assertFalse(entries[0].locked)

    def test_merge_keeps_manual_terms_and_aliases_authoritative(self) -> None:
        manual = [
            GlossaryEntry(
                source="アリス",
                target="手工人名",
                aliases=("アリスちゃん",),
                category="Person",
                locked=False,
            )
        ]
        generated = [
            GlossaryEntry(source="アリス", target="机器", category="Person"),
            GlossaryEntry(source="アリスちゃん", target="机器2", category="Person"),
            GlossaryEntry(source="ボブ", target="鲍勃", category="Person"),
        ]
        merged, adopted = merge_generated_glossary(manual, generated)
        self.assertEqual([entry.source for entry in merged], ["アリス", "ボブ"])
        self.assertEqual(merged[0].target, "手工人名")
        self.assertEqual(adopted, 1)

    def test_alias_that_is_another_entries_source_is_removed(self) -> None:
        source_text = "海部隼鷹と富義が来た。"
        entries, records, warnings = parse_glossary_response(
            _glossary_response(
                [
                    _entry(
                        source="海部隼鷹",
                        target="海部隼鹰",
                        aliases=["富義"],
                    ),
                    _entry(
                        source="富義",
                        target="富义",
                        confidence="medium",
                    ),
                ]
            ),
            source_text=source_text,
            evidence_urls=set(),
        )
        self.assertEqual([entry.source for entry in entries], ["海部隼鷹", "富義"])
        self.assertEqual(entries[0].aliases, ())
        self.assertEqual(records[0]["aliases"], [])
        self.assertEqual(entries[1].target, "富义")
        self.assertTrue(any("歧义别名" in warning for warning in warnings))

    def test_review_rejects_protected_entries_and_bad_targets(self) -> None:
        entries = [
            GlossaryEntry(source="アリス", target="爱丽丝", category="Person"),
            GlossaryEntry(source="作品名", target="作品名", category="Other", notes="作品主标题"),
            GlossaryEntry(source="傘", target="雨伞", category="Item"),
            GlossaryEntry(source="杖", target="手杖", category="Item"),
        ]
        records = [
            {"source": entry.source, "target": entry.target} for entry in entries
        ]
        raw = json.dumps(
            {
                "revisions": [
                    {"source": "アリス", "target": "艾丽斯", "reason": "人名"},
                    {"source": "作品名", "target": "书名", "reason": "标题"},
                    {"source": "傘", "target": "伞具", "notes": "雨具", "reason": "更自然"},
                    {"source": "杖", "target": "つえ", "reason": "假名"},
                    {"source": "不存在", "target": "无", "reason": "无效"},
                ]
            },
            ensure_ascii=False,
        )
        new_entries, new_records, changes, warnings = parse_review_response(
            raw,
            entries=entries,
            records=records,
            reviewable_sources={"傘", "杖"},
        )
        self.assertEqual([entry.target for entry in new_entries], ["爱丽丝", "作品名", "伞具", "手杖"])
        self.assertEqual(new_entries[2].notes, "雨具")
        self.assertEqual(changes[0]["before"], "雨伞")
        self.assertEqual(changes[0]["after"], "伞具")
        self.assertEqual(new_records[2]["target_before_review"], "雨伞")
        self.assertTrue(any("受保护条目" in warning for warning in warnings))
        self.assertTrue(any("含假名" in warning for warning in warnings))
        self.assertTrue(any("source 不存在" in warning for warning in warnings))


class GenerateGlossaryTests(unittest.TestCase):
    def test_generation_uses_local_text_and_only_fetches_wikipedia(self) -> None:
        source_text = "アリスは主人公だ。"
        wiki_url = "https://ja.wikipedia.org/wiki/アリス"
        evil_url = "https://evil.example/wiki/アリス"
        client = FakeGlossaryClient(
            [
                _candidate_response(),
                _glossary_response([_entry(evidence_urls=[wiki_url])]),
            ],
            search_results=[
                {"url": evil_url, "title": "evil", "summary": "evil summary"},
                {
                    "url": wiki_url,
                    "title": "アリス",
                    "summary": "主人公",
                    "content": "アリスは主人公である。",
                },
            ],
        )
        blocks = [type("B", (), {"text": source_text})()]
        result = generate_glossary(
            blocks, book_hint="book", client=client, config=AppConfig().normalize()
        )
        self.assertEqual(len(result.entries), 1)
        self.assertEqual(result.entries[0].source, "アリス")
        self.assertEqual(result.entries[0].target, "爱丽丝")
        self.assertEqual(result.entries[0].confidence, "high")
        self.assertEqual(result.entries[0].basis, "search_content")
        self.assertEqual(len(client.complete_calls), 2)
        candidate_user = client.complete_calls[0][1]
        self.assertIn(source_text, candidate_user)
        self.assertIn("book", candidate_user)
        self.assertTrue(client.search_queries)
        for query in client.search_queries:
            self.assertTrue(
                query.endswith("site:ja.wikipedia.org OR site:zh.wikipedia.org")
            )
        self.assertEqual(client.fetched_urls, [])
        final_system, final_user = client.complete_calls[1]
        self.assertIn("アリスは主人公である。", final_user)
        self.assertNotIn("evil.example", final_user)
        self.assertNotIn("evil summary", final_user)
        self.assertEqual(result.metadata["entry_count"], 1)
        self.assertEqual(result.metadata["wikipedia_entries"], 1)
        self.assertEqual(result.metadata["evidence_counts"], {"search_content": 1})
        self.assertEqual(result.metadata["inferred_entries"], 0)
        self.assertEqual(result.metadata["ignored_non_wikipedia_results"], 1)
        self.assertEqual(result.metadata["search_requests"], 1)
        self.assertEqual(result.metadata["fetch_requests"], 0)
        self.assertEqual(result.metadata["fetched_pages"], 0)
        self.assertEqual(result.metadata["search_content_pages"], 1)
        self.assertTrue(result.metadata["search_need_content"])
        self.assertEqual(
            result.metadata["network_policy"]["allowed_wikipedia_hosts"],
            ["ja.wikipedia.org", "zh.wikipedia.org"],
        )
        self.assertEqual(result.metadata["reasoning_mode"], "max")
        self.assertEqual(result.metadata["review"]["status"], "skipped")
        review = render_generation_review(result.metadata)
        self.assertIn("ja.wikipedia.org", review)
        self.assertIn("| アリス | 爱丽丝 |", review)
        self.assertIn(wiki_url, review)

    def test_review_pass_fixes_high_risk_target_and_records_revision(self) -> None:
        source_text = "サンプルイベントは世界最高峰のお祭りだ。"
        candidate = json.dumps(
            {
                "work_hint": "",
                "candidates": [
                    {
                        "source": "サンプルイベント",
                        "aliases": ["サンプル"],
                        "category": "Other",
                        "notes": "示例活动说明",
                        "search_query": "サンプルイベント",
                    }
                ],
            },
            ensure_ascii=False,
        )
        client = FakeGlossaryClient(
            [
                candidate,
                _glossary_response(
                    [
                        _entry(
                            source="サンプルイベント",
                            target="示例旧译",
                            category="Other",
                            notes="示例活动说明",
                            confidence="medium",
                        )
                    ]
                ),
                json.dumps(
                    {
                        "revisions": [
                            {
                                "source": "サンプルイベント",
                                "target": "示例赛事",
                                "notes": "通称沿用此译名",
                                "reason": "语境是示例活动，不是旧译",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        blocks = [type("B", (), {"text": source_text, "block_id": 7})()]
        result = generate_glossary(
            blocks, book_hint="book", client=client, config=AppConfig().normalize()
        )
        self.assertEqual(len(client.complete_calls), 3)
        self.assertEqual(result.entries[0].target, "示例赛事")
        self.assertEqual(result.entries[0].notes, "通称沿用此译名")
        self.assertEqual(result.metadata["review"]["status"], "completed")
        self.assertEqual(result.metadata["review"]["revision_count"], 1)
        self.assertEqual(
            result.metadata["review"]["revisions"][0]["before"], "示例旧译"
        )
        self.assertEqual(result.metadata["entries"][0]["target"], "示例赛事")
        self.assertEqual(
            result.metadata["entries"][0]["target_before_review"], "示例旧译"
        )
        review_system, review_user = client.complete_calls[2]
        self.assertIn("代入测试", review_system)
        self.assertIn("世界最高峰のお祭り", review_user)
        self.assertIn("示例旧译", review_user)
        review_md = render_generation_review(result.metadata)
        self.assertIn("术语表终审", review_md)
        self.assertIn("示例旧译 → 示例赛事", review_md)

    def test_review_failure_falls_back_to_initial_glossary(self) -> None:
        source_text = "傘は雨具だ。"
        candidate = json.dumps(
            {
                "work_hint": "",
                "candidates": [
                    {
                        "source": "傘",
                        "aliases": [],
                        "category": "Item",
                        "notes": "雨具",
                        "search_query": "傘",
                    }
                ],
            },
            ensure_ascii=False,
        )
        client = FakeGlossaryClient(
            [
                candidate,
                _glossary_response(
                    [_entry(source="傘", target="雨伞", category="Item", notes="雨具")]
                ),
                "not json",
            ]
        )
        result = generate_glossary(
            [type("B", (), {"text": source_text})()],
            book_hint="book",
            client=client,
        )
        self.assertEqual(len(client.complete_calls), 3)
        self.assertEqual(result.entries[0].target, "雨伞")
        self.assertEqual(result.metadata["review"]["status"], "failed")
        self.assertTrue(
            any("术语表终审失败" in warning for warning in result.metadata["warnings"])
        )

    def test_work_hint_retry_without_hint_and_search_failure_are_explicit(self) -> None:
        source_text = "アリスは主人公だ。"
        wiki_url = "https://ja.wikipedia.org/wiki/アリス"

        class FirstEmptySearch(FakeGlossaryClient):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.calls = 0

            def search_web(self, query, *, count=5, need_content=False):
                self.calls += 1
                if self.calls == 1:
                    self.search_queries.append(query)
                    return []
                return super().search_web(query, count=count, need_content=need_content)

        first_empty = FirstEmptySearch(
            [
                _candidate_response(work_hint="架空の作品"),
                _glossary_response([_entry(evidence_urls=[wiki_url])]),
            ],
            search_results=[
                {
                    "url": wiki_url,
                    "title": "アリス",
                    "summary": "同名",
                    "content": "アリスは主人公である。",
                }
            ],
        )
        result = generate_glossary(
            [type("B", (), {"text": source_text})()],
            book_hint="book",
            client=first_empty,
        )
        self.assertEqual(len(first_empty.search_queries), 2)
        self.assertIn("架空の作品", first_empty.search_queries[0])
        self.assertNotIn("架空の作品", first_empty.search_queries[1])
        self.assertEqual(result.metadata["search_requests"], 2)

        failing = FakeGlossaryClient(
            [_candidate_response()],
            search_error=ApiError("search down", kind="server", retryable=True),
        )
        with self.assertRaises(GlossaryGenerationError) as context:
            generate_glossary(
                [type("B", (), {"text": source_text})()],
                book_hint="book",
                client=failing,
            )
        self.assertIn("维基百科检索失败", str(context.exception))
        self.assertEqual(len(failing.complete_calls), 1)

    def test_no_candidates_returns_empty_without_search_or_final_call(self) -> None:
        client = FakeGlossaryClient([json.dumps({"work_hint": "", "candidates": []})])
        result = generate_glossary(
            [type("B", (), {"text": "アリスは主人公だ。"})()],
            book_hint="book",
            client=client,
        )
        self.assertEqual(result.entries, [])
        self.assertEqual(len(client.complete_calls), 1)
        self.assertEqual(client.search_queries, [])
        self.assertEqual(result.metadata["entry_count"], 0)
        self.assertTrue(any("未从解析正文" in warning for warning in result.metadata["warnings"]))

    def test_search_content_is_deduped_and_fetch_is_never_called(self) -> None:
        source_text = "アリスとボブは友達だ。"
        canonical = "https://ja.wikipedia.org/wiki/傘"
        candidates = json.dumps(
            {
                "work_hint": "テスト作品",
                "candidates": [
                    {
                        "source": "アリス",
                        "aliases": [],
                        "category": "Person",
                        "notes": "",
                        "search_query": "アリス",
                    },
                    {
                        "source": "ボブ",
                        "aliases": [],
                        "category": "Person",
                        "notes": "",
                        "search_query": "ボブ",
                    },
                ],
            },
            ensure_ascii=False,
        )

        client = FakeGlossaryClient(
            [candidates, _glossary_response([])],
            search_results=[
                {
                    "url": canonical + "#1",
                    "title": "alias",
                    "summary": "search summary",
                    "content": "検索本文",
                },
                {
                    "url": canonical + "#2",
                    "title": "alias",
                    "summary": "search summary",
                    "content": "検索本文",
                },
            ],
        )
        logs: list[str] = []
        blocks = [type("B", (), {"text": source_text})()]
        result = generate_glossary(
            blocks,
            book_hint="book",
            client=client,
            config=AppConfig().normalize(),
        on_log=log_collector(logs),
        )
        # Two candidates retrieved the same article through different Search
        # fragments.  The canonical URL is stored once and Fetch is never used.
        self.assertEqual(client.fetched_urls, [])
        self.assertEqual(result.metadata["fetch_requests"], 0)
        self.assertEqual(result.metadata["fetched_pages"], 0)
        self.assertEqual(result.metadata["fetch_failure_count"], 0)
        self.assertEqual(result.metadata["search_content_pages"], 1)
        self.assertEqual(
            result.metadata["candidates"][0]["results"][0]["url"], canonical
        )
        self.assertEqual(
            result.metadata["candidates"][1]["results"][0]["url"], canonical
        )
        summary = next(line for line in logs if "维基百科检索完成" in line)
        self.assertIn("Search 2 次（need_content=true）", summary)
        self.assertIn("取得网页正文 1 个 URL", summary)
        self.assertIn("未调用 Fetch", summary)
        self.assertEqual(
            result.metadata["candidates"][0]["content_urls"], [canonical]
        )
        self.assertEqual(
            result.metadata["candidates"][1]["content_urls"], []
        )

    def test_snippet_only_results_are_marked_search_snippet(self) -> None:
        wiki_url = "https://ja.wikipedia.org/wiki/アリス"
        client = FakeGlossaryClient(
            [
                _candidate_response(),
                _glossary_response([_entry(evidence_urls=[wiki_url])]),
            ],
            search_results=[
                {"url": wiki_url, "title": "アリス", "summary": "概要", "content": ""}
            ],
        )
        result = generate_glossary(
            [type("B", (), {"text": "アリスは主人公だ。"})()],
            book_hint="book",
            client=client,
        )
        self.assertEqual(result.entries[0].basis, "search_snippet")
        self.assertEqual(result.metadata["search_content_pages"], 0)
        self.assertEqual(result.metadata["evidence_counts"], {"search_snippet": 1})


class DeepSeekSearchFetchClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stub = ApiStubServer()
        self.addCleanup(self.stub.close)

    def _client(self, retries: int = 0) -> ApiClient:
        return ApiClient(
            "sk-test-search",
            base_url=self.stub.base_url,
            model="deepseek-flash",
            retries=retries,
            max_retry_wait_seconds=0,
            timeout_seconds=10,
        )

    def test_search_web_uses_documented_endpoint_and_counts(self) -> None:
        payload = {
            "results": [
                {
                    "url": "https://ja.wikipedia.org/wiki/アリス",
                    "title": "アリス",
                    "summary": "主人公",
                    "content": "",
                }
            ]
        }
        self.stub.queue(200, payload)
        client = self._client()
        self.addCleanup(client.close)
        results = client.search_web("アリス site:ja.wikipedia.org", count=5)
        self.assertEqual(len(results), 1)
        request = self.stub.requests[-1]
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["path"], "/v1/tools/search")
        self.assertEqual(request["headers"]["authorization"], "Bearer sk-test-search")
        self.assertEqual(
            request["body"],
            {"query": "アリス site:ja.wikipedia.org", "count": 5, "need_content": False},
        )
        self.assertEqual(client.search_calls, 1)
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.fetch_calls, 0)

    def test_fetch_url_uses_documented_endpoint_and_retries_server_errors(self) -> None:
        page = {"title": "アリス", "content": "# アリス\n主人公。"}
        self.stub.queue(500, {"error": {"message": "busy"}})
        self.stub.queue(200, page)
        client = self._client(retries=1)
        self.addCleanup(client.close)
        result = client.fetch_url("https://ja.wikipedia.org/wiki/アリス")
        self.assertEqual(result, page)
        self.assertEqual([r["path"] for r in self.stub.requests], ["/v1/tools/fetch", "/v1/tools/fetch"])
        self.assertEqual(
            self.stub.requests[-1]["body"],
            {"url": "https://ja.wikipedia.org/wiki/アリス"},
        )
        self.assertEqual(client.fetch_calls, 1)
        self.assertEqual(client.calls, 1)
        self.assertEqual(len(client.retry_delays), 1)

    def test_fetch_not_found_is_an_explicit_web_tool_error(self) -> None:
        self.stub.queue(404, {"error": {"message": "not found"}})
        client = self._client()
        self.addCleanup(client.close)
        with self.assertRaises(ApiError) as context:
            client.fetch_url("https://ja.wikipedia.org/wiki/不足")
        self.assertEqual(context.exception.kind, "web_tool")
        self.assertIn("网页抓取", str(context.exception))
        self.assertEqual(client.fetch_calls, 0)

    def test_invalid_search_and_fetch_inputs_are_rejected_locally(self) -> None:
        client = self._client()
        self.addCleanup(client.close)
        for kwargs in ({"query": ""}, {"query": "x" * 10001}, {"query": "x", "count": 0}, {"query": "x", "count": 51}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ApiError):
                    client.search_web(**kwargs)
        with self.assertRaises(ApiError):
            client.fetch_url("")
        self.assertEqual(self.stub.requests, [])


class GlossaryPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input_dir = self.root / "book"
        self.output_dir = self.root / "out"
        make_book_images(self.input_dir)
        self.config = default_test_config()
        self.config.glossary_generation.enabled = True
        self.engine = FakeOcrEngine(page_lines_for_book())
        self.wiki_url = "https://ja.wikipedia.org/wiki/傘"

    def _glossary_client(self) -> FakeGlossaryClient:
        return FakeGlossaryClient(
            [
                _candidate_response(source="傘", aliases=[], work_hint="テスト作品"),
                _glossary_response([_entry(source="傘", target="雨伞", evidence_urls=[self.wiki_url])]),
            ],
            search_results=[
                {"url": "https://evil.example/傘", "title": "evil", "summary": "bad"},
                {
                    "url": self.wiki_url,
                    "title": "傘",
                    "summary": "雨具",
                    "content": "傘は雨具である。",
                },
            ],
        )

    def test_stage_runs_after_parse_before_translation_and_feeds_glossary(self) -> None:
        glossary_client = self._glossary_client()
        translation_client = FakeTranslationClient()
        seen_prompts: list[str] = []
        original_complete = translation_client.complete

        def recording_complete(system_prompt, user_prompt, history=None):
            seen_prompts.append(user_prompt)
            return original_complete(system_prompt, user_prompt, history)

        translation_client.complete = recording_complete  # type: ignore[method-assign]
        phases: list[str] = []

        def on_progress(phase, current, total, message):
            if not phases or phases[-1] != phase:
                phases.append(phase)

        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=translation_client,
            glossary_client=glossary_client,
            ocr_engine_factory=lambda _cfg: self.engine,
            progress_callback=on_progress,
        )
        self.assertLess(phases.index("clean"), phases.index("glossary"))
        self.assertLess(phases.index("glossary"), phases.index("translate"))
        self.assertIn("glossary", phases)
        self.assertEqual(glossary_client.complete_calls.__len__(), 2)
        self.assertEqual(len(translation_client.history_calls), 1)
        self.assertTrue(any("傘 → 雨伞" in prompt for prompt in seen_prompts))
        self.assertTrue(
            any(
                "依据：Search 返回的维基正文" in prompt and "置信度：高" in prompt
                for prompt in seen_prompts
            )
        )

        glossary_path = self.output_dir / "work" / "generated_glossary.json"
        entries = load_glossary(glossary_path)
        self.assertEqual([(entry.source, entry.target) for entry in entries], [("傘", "雨伞")])
        self.assertFalse(entries[0].locked)
        report_json = json.loads(
            (self.output_dir / "work" / "reports" / "glossary_generation.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(report_json["wikipedia_entries"], 1)
        self.assertEqual(report_json["evidence_counts"], {"search_content": 1})
        self.assertEqual(report_json["ignored_non_wikipedia_results"], 1)
        self.assertIn("ja.wikipedia.org", report_json["network_policy"]["allowed_wikipedia_hosts"][0])
        review = (
            self.output_dir / "work" / "reports" / "glossary_generation.md"
        ).read_text(encoding="utf-8")
        self.assertIn("傘", review)
        self.assertIn(self.wiki_url, review)

        summary = json.loads(
            (self.output_dir / "work" / "reports" / "run_summary.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(summary["glossary"]["generated_entries"], 1)
        self.assertEqual(summary["glossary"]["generated_entries_used"], 1)
        self.assertEqual(
            summary["glossary"]["generation_evidence_counts"],
            {"search_content": 1},
        )
        self.assertEqual(summary["glossary"]["manual_entries"], 0)
        self.assertEqual(summary["glossary"]["entries_used"], 1)
        self.assertTrue(summary["glossary"]["generation_performed"])
        self.assertEqual(summary["glossary"]["generation_search_requests"], 1)
        self.assertEqual(summary["glossary"]["generation_fetch_requests"], 0)
        self.assertEqual(summary["glossary"]["generation_search_content_pages"], 1)
        self.assertEqual(summary["glossary"]["generation_review_status"], "skipped")
        self.assertEqual(summary["glossary"]["generation_review_revisions"], 0)
        self.assertEqual(result.glossary_entries_used, 1)
        self.assertEqual(result.api_calls, 1)
        # The dedicated glossary client is not the translation client, so the
        # translation summary counts only the one translation call.
        self.assertEqual(translation_client.calls, 1)

    def test_manual_glossary_beats_generated_and_generated_file_is_still_written(self) -> None:
        manual = self.root / "manual.json"
        manual.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "entries": [
                        {
                            "source": "傘",
                            "target": "手工雨伞",
                            "aliases": [],
                            "category": "Item",
                            "notes": "人工",
                            "locked": False,
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.config.translation.glossary_path = str(manual)
        glossary_client = self._glossary_client()
        translation_client = FakeTranslationClient()
        seen_prompts: list[str] = []
        original_complete = translation_client.complete

        def recording_complete(system_prompt, user_prompt, history=None):
            seen_prompts.append(user_prompt)
            return original_complete(system_prompt, user_prompt, history)

        translation_client.complete = recording_complete  # type: ignore[method-assign]
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=translation_client,
            glossary_client=glossary_client,
            ocr_engine_factory=lambda _cfg: self.engine,
        )
        self.assertTrue(any("傘 → 手工雨伞" in prompt for prompt in seen_prompts))
        self.assertFalse(any("傘 → 雨伞" in prompt for prompt in seen_prompts))
        self.assertEqual(len(load_glossary(self.output_dir / "work" / "generated_glossary.json")), 1)
        summary = json.loads(
            (self.output_dir / "work" / "reports" / "run_summary.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(summary["glossary"]["manual_entries"], 1)
        self.assertEqual(summary["glossary"]["generated_entries"], 1)
        self.assertEqual(summary["glossary"]["generated_entries_used"], 0)
        self.assertEqual(summary["glossary"]["entries_used"], 1)
        self.assertEqual(result.glossary_entries_used, 1)

    def test_fetch_is_not_called_and_warnings_stay_summarized(self) -> None:
        glossary_client = FakeGlossaryClient(
            [
                _candidate_response(source="傘", aliases=[], work_hint="テスト作品"),
                _glossary_response(
                    [
                        _entry(
                            source="傘",
                            target="雨伞",
                            evidence_urls=[
                                self.wiki_url,
                                "https://evil.example/not-shown",
                            ],
                        )
                    ]
                ),
            ],
            search_results=[
                {
                    "url": self.wiki_url,
                    "title": "傘",
                    "summary": "雨具",
                    "content": "傘は雨具である。",
                }
            ],
        )
        logs: list[str] = []
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=FakeTranslationClient(),
            glossary_client=glossary_client,
            ocr_engine_factory=lambda _cfg: FakeOcrEngine(page_lines_for_book()),
            log_callback=log_collector(logs),
        )
        self.assertTrue(result.zh_markdown and result.zh_markdown.exists())
        self.assertEqual(glossary_client.fetched_urls, [])
        summary_lines = [
            line for line in logs if "自动术语表生成有 1 条警告" in line
        ]
        self.assertEqual(len(summary_lines), 1)
        self.assertIn("glossary_generation.md", summary_lines[0])
        first_translation = next(
            index for index, line in enumerate(logs) if "翻译完成" in line
        )
        self.assertLess(logs.index(summary_lines[0]), first_translation)
        self.assertTrue(
            any("未提供的链接" in warning for warning in result.warnings)
        )
        report = json.loads(
            (
                self.output_dir / "work" / "reports" / "glossary_generation.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(report["fetch_failure_count"], 0)
        self.assertEqual(report["fetch_failures"], [])
        self.assertEqual(report["fetch_requests"], 0)
        self.assertEqual(report["search_content_pages"], 1)
        self.assertIn("未调用 Fetch", next(
            line for line in logs if "维基百科检索完成" in line
        ))

    def test_parse_only_and_export_only_skip_glossary_generation(self) -> None:
        engine = FakeOcrEngine(page_lines_for_book())
        run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            parse_only=True,
            ocr_engine_factory=lambda _cfg: engine,
        )
        self.assertFalse((self.output_dir / "work" / "generated_glossary.json").exists())
        self.assertFalse(
            (self.output_dir / "work" / "reports" / "glossary_generation.json").exists()
        )

        # Now make a normal run with a fresh glossary client, then export-only
        # must not call glossary generation (or any API) again.
        first_client = self._glossary_client()
        translation_client = FakeTranslationClient()
        run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=translation_client,
            glossary_client=first_client,
            ocr_engine_factory=lambda _cfg: FakeOcrEngine(page_lines_for_book()),
        )
        self.assertEqual(len(first_client.complete_calls), 2)
        export_client = FakeGlossaryClient([])
        export_translation = FakeTranslationClient()
        export = run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=export_translation,
            glossary_client=export_client,
            export_only=True,
        )
        self.assertEqual(len(export_client.complete_calls), 0)
        self.assertEqual(export_client.search_queries, [])
        self.assertEqual(export_translation.calls, 0)
        self.assertTrue(export.zh_markdown and export.zh_markdown.exists())

    def test_generation_failure_stops_before_translation(self) -> None:
        failing_client = FakeGlossaryClient(
            [_candidate_response(source="傘")],
            search_error=ApiError("boom", kind="server", retryable=True),
        )
        translation_client = FakeTranslationClient()
        with self.assertRaises(GlossaryGenerationError):
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self.config,
                client=translation_client,
                glossary_client=failing_client,
                ocr_engine_factory=lambda _cfg: FakeOcrEngine(page_lines_for_book()),
            )
        self.assertEqual(translation_client.calls, 0)
        self.assertFalse((self.output_dir / "book_zh.md").exists())

    def test_disabled_generation_is_skipped(self) -> None:
        self.config.glossary_generation.enabled = False
        glossary_client = FakeGlossaryClient([])
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=FakeTranslationClient(),
            glossary_client=glossary_client,
            ocr_engine_factory=lambda _cfg: FakeOcrEngine(page_lines_for_book()),
        )
        self.assertEqual(glossary_client.complete_calls, [])
        self.assertEqual(result.glossary_generation, {})
        self.assertFalse((self.output_dir / "work" / "generated_glossary.json").exists())


if __name__ == "__main__":
    unittest.main()
