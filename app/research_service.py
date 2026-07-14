from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from openai import APIStatusError, AuthenticationError, OpenAI, RateLimitError
from pydantic import ValidationError

from app.models import Candidate, Claim, ResearchContent, Source


SYSTEM_PROMPT = """你是一名严谨的中文科技新闻研究员。使用联网搜索核实输入新闻，优先一手来源。
区分已确认事实、媒体报道、合理推断和未核实信息，不要把推测写成事实。
只返回 Markdown 正文，不要返回 JSON，不要使用 Markdown 代码围栏，也不要解释输出格式。
必须使用以下二级标题，且不要改名：
## 一句话概述
## 事件内容
## 背景
## 核心机制
## 为什么重要
## 潜在影响
## 争议与不确定性
## 时间线
## 视频科普要点
## 核心结论与证据
## 来源
时间线、视频科普要点、核心结论与证据、来源使用 Markdown 列表。来源使用 [标题](URL) 格式。"""


SECTION_ALIASES = {
    "一句话概述": "one_sentence_summary",
    "概述": "one_sentence_summary",
    "摘要": "one_sentence_summary",
    "事件内容": "event",
    "事件": "event",
    "新闻内容": "event",
    "背景": "background",
    "事件背景": "background",
    "核心机制": "core_mechanism",
    "机制": "core_mechanism",
    "为什么重要": "why_it_matters",
    "重要性": "why_it_matters",
    "潜在影响": "potential_impact",
    "影响": "potential_impact",
    "争议与不确定性": "controversies_and_uncertainties",
    "争议和不确定性": "controversies_and_uncertainties",
    "不确定性": "controversies_and_uncertainties",
    "时间线": "timeline",
    "视频科普要点": "video_key_points",
    "视频要点": "video_key_points",
    "核心结论与证据": "claims",
    "核心结论": "claims",
    "结论与证据": "claims",
    "来源": "sources",
    "参考来源": "sources",
    "参考资料": "sources",
}

REQUIRED_SECTIONS = {
    "one_sentence_summary": "一句话概述",
    "event": "事件内容",
    "background": "背景",
    "core_mechanism": "核心机制",
    "why_it_matters": "为什么重要",
    "potential_impact": "潜在影响",
    "controversies_and_uncertainties": "争议与不确定性",
    "video_key_points": "视频科普要点",
    "claims": "核心结论与证据",
    "sources": "来源",
}


@dataclass(frozen=True)
class ResearchResult:
    markdown: str
    content: ResearchContent
    warnings: list[str]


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
            max_retries=0,
            timeout=240,
        )
        self.model = model

    def research(
        self, requested_title: str, item: Candidate, artifact_dir: Path | None = None
    ) -> ResearchResult:
        prompt = f"""研究以下新闻并用中文输出完整 Markdown 报告。

用户题目：{requested_title}
邮件原始标题：{item.title}
邮件摘要：{item.summary}
原始链接：{item.url}

至少尝试用两个相互独立的来源核实核心结论。严格使用系统消息指定的二级标题。
"""
        # A research task intentionally makes exactly one model request. Any
        # format recovery after this point is deterministic and local.
        response = self._completion(
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            tools=[
                {
                    "type": "openrouter:web_search",
                    "parameters": {"engine": "auto", "max_results": 8, "max_total_results": 16},
                }
            ],
        )
        self._save_response(response, artifact_dir, "research_response_raw.json")
        message_payload = self._message_payload(response.choices[0].message)
        raw = self._message_text(message_payload)
        citations = self._citation_sources(message_payload)
        markdown = self._canonical_markdown(raw, citations)
        content, warnings = self.parse_markdown(markdown, citations)
        return ResearchResult(markdown=markdown, content=content, warnings=warnings)

    def _completion(self, messages: list[dict[str, str]], tools: list | None = None):
        kwargs: dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            kwargs["tools"] = tools
        try:
            return self.client.chat.completions.create(**kwargs)
        except AuthenticationError as exc:
            raise RuntimeError("OpenRouter API Key 无效或已撤销，请检查 secrets/.env。") from exc
        except RateLimitError as exc:
            raise RuntimeError("OpenRouter 请求被限流或账户没有可用余额，请检查 OpenRouter Credits。") from exc
        except APIStatusError as exc:
            raise RuntimeError(f"OpenRouter 请求失败（HTTP {exc.status_code}），请检查模型 ID、余额和账户状态。") from exc

    @classmethod
    def parse_markdown(
        cls, markdown: str, supplemental_sources: list[Source] | None = None
    ) -> tuple[ResearchContent, list[str]]:
        markdown = cls._strip_outer_fence(markdown).strip()
        sections: dict[str, list[str]] = {}
        current: str | None = None
        preamble: list[str] = []
        for line in markdown.splitlines():
            heading = re.match(r"^#{1,6}\s*(.*?)\s*#*\s*$", line.strip())
            if heading:
                key = cls._heading_key(heading.group(1))
                current = SECTION_ALIASES.get(key)
                if current:
                    sections.setdefault(current, [])
                continue
            if current:
                sections[current].append(line)
            elif line.strip():
                preamble.append(line)

        values = {key: "\n".join(lines).strip() for key, lines in sections.items()}
        warnings = [
            f"缺少“{label}”章节。"
            for key, label in REQUIRED_SECTIONS.items()
            if not values.get(key)
        ]
        first_text = cls._first_nonempty(markdown)
        summary = cls._plain_text(values.get("one_sentence_summary", "")) or first_text[:500]
        event = values.get("event", "").strip() or markdown

        timeline = cls._list_items(values.get("timeline", ""))
        video_points = cls._list_items(values.get("video_key_points", ""))
        claim_lines = cls._list_items(values.get("claims", ""))
        inline_sources = cls._inline_sources(markdown)
        sources = cls._merge_sources(inline_sources, supplemental_sources or [])
        source_urls = {str(source.url) for source in sources}
        claims: list[Claim] = []
        active_certainty = "inference"
        category_certainties = {
            "已确认事实": "confirmed",
            "媒体报道": "reported",
            "媒体报道未经独立验证": "reported",
            "合理推断": "inference",
            "未核实信息": "unverified",
        }
        for line in claim_lines:
            category = re.sub(r"[\s*：:（）()]", "", line)
            if category in category_certainties:
                active_certainty = category_certainties[category]
                continue
            urls = [url for url in cls._urls(line) if url in source_urls]
            text = re.sub(r"\[([^\]]+)\]\(https?://[^)\s]+\)", r"\1", line)
            text = re.sub(r"https?://\S+", "", text).strip(" ：:（）()")
            certainty = active_certainty
            if re.search(r"已确认|confirmed", line, re.IGNORECASE):
                certainty = "confirmed"
            elif re.search(r"报道|reported", line, re.IGNORECASE):
                certainty = "reported"
            elif re.search(r"未核实|unverified", line, re.IGNORECASE):
                certainty = "unverified"
            if text:
                claims.append(Claim(id=f"c{len(claims) + 1}", text=text, certainty=certainty, source_urls=urls))

        if len(sources) < 2:
            warnings.append(f"有效来源不足两个，当前识别到 {len(sources)} 个。")
        if claim_lines and not claims:
            warnings.append("未能从“核心结论与证据”章节识别有效结论。")
        for claim in claims:
            if claim.certainty == "confirmed" and not claim.source_urls and not sources:
                warnings.append(f"已确认结论 {claim.id} 没有可识别的来源链接。")

        content = ResearchContent(
            one_sentence_summary=summary,
            event=event,
            background=values.get("background", "").strip(),
            core_mechanism=values.get("core_mechanism", "").strip(),
            why_it_matters=values.get("why_it_matters", "").strip(),
            potential_impact=values.get("potential_impact", "").strip(),
            controversies_and_uncertainties=values.get("controversies_and_uncertainties", "").strip(),
            video_key_points=video_points,
            timeline=timeline,
            claims=claims,
            sources=sources,
        )
        return content, list(dict.fromkeys(warnings))

    @classmethod
    def _canonical_markdown(cls, raw: str, citations: list[Source]) -> str:
        markdown = cls._strip_outer_fence(raw).strip()
        if not markdown:
            markdown = "# 新闻研究报告\n"
        # Plain URLs may appear in claims without being a usable source-list
        # entry. Only a Markdown link counts as already preserved canonically.
        existing = {
            url for _, url in re.findall(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", markdown)
        }
        missing = [source for source in citations if str(source.url) not in existing]
        if missing:
            if not re.search(r"^#{1,6}\s*(?:来源|参考来源|参考资料)\s*$", markdown, re.MULTILINE):
                markdown += "\n\n## 来源\n"
            markdown += "\n" + "\n".join(f"- [{source.title}]({source.url})" for source in missing)
        return markdown.rstrip() + "\n"

    @staticmethod
    def _strip_outer_fence(text: str) -> str:
        match = re.match(r"^\s*```(?:markdown|md)?\s*\n([\s\S]*?)\n```\s*$", text, re.IGNORECASE)
        return match.group(1) if match else text

    @staticmethod
    def _heading_key(value: str) -> str:
        return re.sub(r"[\s：:、，,。.!！?？（）()\-_]", "", value).strip()

    @staticmethod
    def _first_nonempty(markdown: str) -> str:
        for line in markdown.splitlines():
            text = line.strip()
            if text and not text.startswith("#"):
                return ResearchService._plain_text(text)
        return ""

    @staticmethod
    def _plain_text(value: str) -> str:
        value = re.sub(r"^[-*+]\s+", "", value.strip())
        return re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", value).strip()

    @staticmethod
    def _list_items(value: str) -> list[str]:
        items: list[str] = []
        current = ""
        for line in value.splitlines():
            match = re.match(r"^\s*(?:[-*+] |\d+[.)、]\s*)(.+)$", line)
            if match:
                if current:
                    items.append(current.strip())
                current = match.group(1).strip()
            elif line.strip():
                current = f"{current} {line.strip()}".strip()
        if current:
            items.append(current.strip())
        return items

    @staticmethod
    def _urls(text: str) -> list[str]:
        pattern = r"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+"
        return [url.rstrip(".,;:!?)\"'") for url in re.findall(pattern, text)]

    @staticmethod
    def _message_payload(message: Any) -> dict[str, Any]:
        if hasattr(message, "model_dump"):
            return message.model_dump(mode="json")
        payload = {"content": getattr(message, "content", "")}
        for field in ("annotations", "reasoning", "reasoning_details"):
            value = getattr(message, field, None)
            if value:
                payload[field] = value
        return payload

    @staticmethod
    def _message_text(payload: dict[str, Any]) -> str:
        content = payload.get("content")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict):
                    text = block.get("text") or block.get("content")
                    if isinstance(text, str):
                        parts.append(text)
            return "\n".join(parts).strip()
        return ""

    @staticmethod
    def _citation_sources(payload: dict[str, Any]) -> list[Source]:
        results: list[Source] = []
        annotations = payload.get("annotations") or []
        for annotation in annotations:
            if not isinstance(annotation, dict) or annotation.get("type") != "url_citation":
                continue
            detail = annotation.get("url_citation") if isinstance(annotation.get("url_citation"), dict) else annotation
            url = str(detail.get("url") or "").strip()
            publisher = urlparse(url).netloc
            try:
                results.append(Source(
                    title=str(detail.get("title") or publisher or url).strip(),
                    url=url,
                    publisher=publisher,
                    source_type="other",
                ))
            except ValidationError:
                continue
        return ResearchService._merge_sources(results)

    @staticmethod
    def _inline_sources(text: str) -> list[Source]:
        results: list[Source] = []
        links = re.findall(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", text)
        without_links = re.sub(r"\[[^\]]+\]\(https?://[^)\s]+\)", "", text)
        links.extend(("", url) for url in ResearchService._urls(without_links))
        for title, url in links:
            publisher = urlparse(url).netloc
            try:
                results.append(Source(
                    title=title.strip() or publisher or url,
                    url=url,
                    publisher=publisher,
                    source_type="other",
                ))
            except ValidationError:
                continue
        return ResearchService._merge_sources(results)

    @staticmethod
    def _merge_sources(*groups: list[Source]) -> list[Source]:
        merged: list[Source] = []
        seen: set[str] = set()
        for group in groups:
            for source in group:
                url = str(source.url)
                if url not in seen:
                    seen.add(url)
                    merged.append(source)
        return merged

    @staticmethod
    def _save_response(response: Any, artifact_dir: Path | None, filename: str) -> None:
        if artifact_dir is None:
            return
        if hasattr(response, "model_dump"):
            payload = response.model_dump(mode="json")
        else:
            message = response.choices[0].message
            payload = {"choices": [{"message": ResearchService._message_payload(message)}]}
        ResearchService._atomic_json(artifact_dir / filename, payload)

    @staticmethod
    def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".part")
        try:
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def result_document(
    task: dict[str, Any], email: dict[str, Any], match: Candidate, result: ResearchResult
) -> dict[str, Any]:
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
        "research_markdown": result.markdown,
        "research_parse_warnings": result.warnings,
        "research": result.content.model_dump(mode="json"),
    }
