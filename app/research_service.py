from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from openai import APIStatusError, AuthenticationError, OpenAI, RateLimitError

from app.models import Candidate, ResearchContent


SYSTEM_PROMPT = """你是一名严谨的中文科技新闻研究员。使用联网搜索核实输入新闻，优先一手来源。
区分 confirmed、reported、inference、unverified。不要把推测写成事实。每个核心 claim 必须关联实际来源 URL。
只返回合法 JSON，不使用 Markdown 代码围栏。字段必须完全遵守用户给出的结构。"""


class ResearchService:
    def __init__(self, api_key: str, model: str, base_url: str = "https://openrouter.ai/api/v1"):
        if not api_key:
            raise RuntimeError("尚未配置 OPENROUTER_API_KEY，请填写 secrets/.env。")
        self.client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            default_headers={
                "HTTP-Referer": "http://127.0.0.1:8000",
                "X-OpenRouter-Title": "AlphaSignal News Research",
            },
            max_retries=2,
            timeout=240,
        )
        self.model = model

    def research(self, requested_title: str, item: Candidate) -> ResearchContent:
        schema = ResearchContent.model_json_schema()
        prompt = f"""研究以下新闻并用中文输出完整报告。

用户题目：{requested_title}
邮件原始标题：{item.title}
邮件摘要：{item.summary}
原始链接：{item.url}

必须尝试用至少两个相互独立的来源核实核心结论。JSON Schema：
{json.dumps(schema, ensure_ascii=False)}
"""
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "research_content",
                        "strict": True,
                        "schema": schema,
                    },
                },
                tools=[  # OpenRouter server tool; executed by OpenRouter, not locally.
                    {
                        "type": "openrouter:web_search",
                        "parameters": {
                            "engine": "auto",
                            "max_results": 8,
                            "max_total_results": 16,
                        },
                    }
                ],
            )
        except AuthenticationError as exc:
            raise RuntimeError("OpenRouter API Key 无效或已撤销，请检查 secrets/.env。") from exc
        except RateLimitError as exc:
            raise RuntimeError("OpenRouter 请求被限流或账户没有可用余额，请检查 OpenRouter Credits。") from exc
        except APIStatusError as exc:
            raise RuntimeError(f"OpenRouter 请求失败（HTTP {exc.status_code}），请检查模型 ID、余额和账户状态。") from exc
        raw = (response.choices[0].message.content or "").strip()
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise ValueError("Grok 4.5 未返回可解析的 JSON。")
        content = ResearchContent.model_validate_json(match.group(0))
        self._validate_citations(content)
        return content

    @staticmethod
    def _validate_citations(content: ResearchContent) -> None:
        source_urls = {str(source.url) for source in content.sources}
        if len(source_urls) < 2:
            raise ValueError("来源不足：完整报告至少需要两个独立来源。")
        for claim in content.claims:
            for url in claim.source_urls:
                if str(url) not in source_urls:
                    raise ValueError(f"结论 {claim.id} 引用了来源清单之外的 URL。")
            if claim.certainty == "confirmed" and len({str(url) for url in claim.source_urls}) < 1:
                raise ValueError(f"已确认结论 {claim.id} 缺少来源。")


def result_document(task: dict[str, Any], email: dict[str, Any], match: Candidate, content: ResearchContent) -> dict[str, Any]:
    return {
        "task": {
            "id": task["id"],
            "requested_date": task["requested_date"],
            "requested_title": task["requested_title"],
            "version": task["version"],
            "researched_at": datetime.now(timezone.utc).isoformat(),
        },
        "email": {
            "message_id": email["id"],
            "provider": email["provider"],
            "subject": email["subject"],
            "from": email["from"],
            "received_at": email["received_at"],
        },
        "match": match.model_dump(mode="json"),
        "research": content.model_dump(mode="json"),
    }
