from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.models import ResearchContent
from app.paths import inside_root, workspace_path


def slugify(value: str) -> str:
    value = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", value.strip(), flags=re.UNICODE)
    return value.strip("-")[:80] or "news"


def result_folder(task: dict[str, Any]) -> Path:
    return workspace_path(
        "data", "research", task["requested_date"], slugify(task["requested_title"]), f'v{task["version"]:03d}', create_dir=True
    )


def write_result(document: dict[str, Any], markdown: str) -> tuple[Path, Path]:
    folder = result_folder(document["task"])
    json_path = inside_root(folder / "research.json")
    markdown_path = inside_root(folder / "research.md")
    json_path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown_path.write_text(markdown, encoding="utf-8")
    return markdown_path, json_path


def to_markdown(content: ResearchContent) -> str:
    lines = [
        "# 新闻研究报告",
        "",
        "## 一句话概述",
        "",
        content.one_sentence_summary,
        "",
        "## 事件内容",
        "",
        content.event,
        "",
        "## 背景",
        "",
        content.background,
        "",
        "## 核心机制",
        "",
        content.core_mechanism,
        "",
        "## 为什么重要",
        "",
        content.why_it_matters,
        "",
        "## 潜在影响",
        "",
        content.potential_impact,
        "",
        "## 争议与不确定性",
        "",
        content.controversies_and_uncertainties,
        "",
        "## 时间线",
        "",
        *[f"- {item}" for item in content.timeline],
        "",
        "## 视频科普要点",
        "",
        *[f"- {item}" for item in content.video_key_points],
        "",
        "## 核心结论与证据",
        "",
    ]
    for claim in content.claims:
        links = "、".join(str(url) for url in claim.source_urls) or "无"
        lines.append(f"- **{claim.certainty}**：{claim.text}（来源：{links}）")
    lines.extend(["", "## 来源", ""])
    for source in content.sources:
        detail = " / ".join(part for part in (source.publisher, source.published_at, source.source_type) if part)
        lines.append(f"- [{source.title}]({source.url}){f' — {detail}' if detail else ''}")
    return "\n".join(lines).rstrip() + "\n"
