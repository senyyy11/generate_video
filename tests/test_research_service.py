import json
from types import SimpleNamespace

import app.research_service as module
from app.models import Candidate


def test_openrouter_grok_request_uses_web_search_and_validates_json(monkeypatch):
    payload = {
        "one_sentence_summary": "测试摘要",
        "event": "测试事件",
        "background": "测试背景",
        "core_mechanism": "测试机制",
        "why_it_matters": "测试意义",
        "potential_impact": "测试影响",
        "controversies_and_uncertainties": "暂无",
        "video_key_points": ["要点"],
        "timeline": [],
        "claims": [
            {"id": "c1", "text": "结论", "certainty": "confirmed", "source_urls": ["https://example.com/a"]}
        ],
        "sources": [
            {"title": "A", "url": "https://example.com/a", "publisher": "A", "source_type": "primary", "supports": ["c1"]},
            {"title": "B", "url": "https://example.com/b", "publisher": "B", "source_type": "media", "supports": []},
        ],
    }
    recorded = {}

    class FakeCompletions:
        def create(self, **kwargs):
            recorded.update(kwargs)
            message = SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    class FakeOpenAI:
        def __init__(self, **kwargs):
            recorded["client"] = kwargs
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(module, "OpenAI", FakeOpenAI)
    service = module.ResearchService("test-key", "x-ai/grok-4.5")
    result = service.research("测试新闻", Candidate(title="测试新闻", summary="摘要", url="https://example.com/original"))

    assert result.one_sentence_summary == "测试摘要"
    assert recorded["model"] == "x-ai/grok-4.5"
    assert recorded["client"]["base_url"] == "https://openrouter.ai/api/v1"
    assert recorded["tools"][0]["type"] == "openrouter:web_search"
    assert recorded["response_format"]["type"] == "json_schema"
