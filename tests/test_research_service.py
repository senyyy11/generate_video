import json
from types import SimpleNamespace

import app.research_service as module
from app.models import Candidate


COMPLETE_MARKDOWN = """# 新闻研究报告

## 一句话概述
测试摘要

## 事件内容
测试事件。

## 背景
测试背景。

## 核心机制
测试机制。

## 为什么重要
测试意义。

## 潜在影响
测试影响。

## 争议与不确定性
仍有不确定性。

## 时间线
- 2026 年：事件发生

## 视频科普要点
- 要点一

## 核心结论与证据
- 已确认：结论一 https://example.com/a

## 来源
- [来源 A](https://example.com/a)
- [来源 B](https://example.org/b)
"""


def fake_client(monkeypatch, content, annotations=None):
    recorded = {"calls": []}

    class FakeCompletions:
        def create(self, **kwargs):
            recorded["calls"].append(kwargs)
            message = SimpleNamespace(content=content, annotations=annotations or [])
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    class FakeOpenAI:
        def __init__(self, **kwargs):
            recorded["client"] = kwargs
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(module, "OpenAI", FakeOpenAI)
    return recorded


def test_research_uses_one_markdown_request_with_web_search(monkeypatch):
    recorded = fake_client(monkeypatch, COMPLETE_MARKDOWN)
    result = module.ResearchService("test-key", "x-ai/grok-4.5").research(
        "测试新闻", Candidate(title="测试新闻", summary="摘要", url="https://example.com/original")
    )

    assert result.content.one_sentence_summary == "测试摘要"
    assert result.warnings == []
    assert len(recorded["calls"]) == 1
    request = recorded["calls"][0]
    assert request["model"] == "x-ai/grok-4.5"
    assert request["tools"][0]["type"] == "openrouter:web_search"
    assert "response_format" not in request
    assert "extra_body" not in request
    assert recorded["client"]["max_retries"] == 0


def test_incomplete_response_is_kept_and_never_repaired_by_model(monkeypatch, tmp_path):
    prose = "联网研究已完成，但模型没有使用指定标题。来源见 https://example.com/a"
    recorded = fake_client(monkeypatch, prose)
    result = module.ResearchService("key", "unstable/model").research(
        "测试", Candidate(title="测试标题", summary="邮件内容", url=""), artifact_dir=tmp_path
    )

    assert len(recorded["calls"]) == 1
    assert prose in result.markdown
    assert result.content.event.strip() == prose
    assert result.warnings
    assert (tmp_path / "research_response_raw.json").exists()
    assert not (tmp_path / "research_format_response_raw.json").exists()


def test_annotations_are_added_to_canonical_markdown_and_json(monkeypatch, tmp_path):
    annotations = [
        {"type": "url_citation", "url_citation": {"url": "https://example.com/a", "title": "A"}},
        {"type": "url_citation", "url_citation": {"url": "https://example.org/b", "title": "B"}},
    ]
    markdown = COMPLETE_MARKDOWN.replace(
        "- [来源 A](https://example.com/a)\n- [来源 B](https://example.org/b)", ""
    )
    recorded = fake_client(monkeypatch, markdown, annotations)
    result = module.ResearchService("key", "model").research(
        "测试", Candidate(title="测试", summary="摘要", url=""), artifact_dir=tmp_path
    )

    assert len(recorded["calls"]) == 1
    assert "[A](https://example.com/a)" in result.markdown
    assert "[B](https://example.org/b)" in result.markdown
    assert len(result.content.sources) == 2
    raw = json.loads((tmp_path / "research_response_raw.json").read_text(encoding="utf-8"))
    assert raw["choices"][0]["message"]["annotations"] == annotations


def test_local_parser_accepts_fence_and_heading_aliases():
    markdown = COMPLETE_MARKDOWN.replace("## 一句话概述", "## 摘要：")
    content, warnings = module.ResearchService.parse_markdown(f"```markdown\n{markdown.strip()}\n```")
    assert content.one_sentence_summary == "测试摘要"
    assert len(content.sources) == 2
    assert warnings == []


def test_local_parser_warns_and_ignores_invalid_source_url():
    markdown = """## 概述
简短概述
## 事件
事件正文
## 来源
- [坏链接](not-a-url)
"""
    content, warnings = module.ResearchService.parse_markdown(markdown)
    assert content.one_sentence_summary == "简短概述"
    assert content.event == "事件正文"
    assert content.sources == []
    assert any("有效来源不足" in warning for warning in warnings)


def test_claim_category_headings_are_not_misread_as_claims():
    markdown = COMPLETE_MARKDOWN.replace(
        "- 已确认：结论一 https://example.com/a",
        "- **已确认事实**：\n  - 结论一\n  - 结论二",
    )
    content, warnings = module.ResearchService.parse_markdown(markdown)
    assert [claim.text for claim in content.claims] == ["结论一", "结论二"]
    assert [claim.id for claim in content.claims] == ["c1", "c2"]
    assert all(claim.certainty == "confirmed" for claim in content.claims)
    assert not any("没有可识别的来源链接" in warning for warning in warnings)
