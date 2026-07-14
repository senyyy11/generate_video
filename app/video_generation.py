from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urljoin, urlparse

import httpx
from dotenv import load_dotenv
from openai import APIStatusError, AuthenticationError, OpenAI, RateLimitError
from pydantic import BaseModel, Field

from app.output import slugify
from app.paths import ROOT, configure_process_environment, inside_root, workspace_path


@dataclass(frozen=True)
class VideoScene:
    index: int
    name: str
    purpose: str
    narration: str
    prompt: str
    duration: int = 8


MIN_VIDEO_SCENES = 7
MAX_FULL_VIDEO_SCENES = 30
MAX_CONCISE_VIDEO_SCENES = 20
MIN_VIDEO_SECONDS = 60
TARGET_MAX_VIDEO_SECONDS = 150
HARD_MAX_VIDEO_SECONDS = 240
MIN_SCENE_SECONDS = 4
MAX_SCENE_SECONDS = 12


class PlannedVideoScene(BaseModel):
    section: Literal["结论钩子", "事件说明", "背景", "核心机制", "为什么重要", "潜在影响", "限制与争议", "证据与演示", "结论"]
    purpose: str = Field(min_length=1, max_length=80)
    narration: str = Field(min_length=1)


class ConciseVideoScript(BaseModel):
    title: str
    scenes: list[PlannedVideoScene]


def _text(value: Any) -> str:
    return str(value or "").strip()


def _narration_limit() -> int:
    duration = max(1, int(os.getenv("VIDEO_SCENE_DURATION", "8")))
    chars_per_minute = max(60, int(os.getenv("VIDEO_NARRATION_CHARS_PER_MINUTE", "250")))
    return max(1, math.floor(duration * chars_per_minute / 60))


def _split_narration(value: Any, limit: int | None = None) -> list[str]:
    """Split model-written research into scene-sized semantic chunks."""
    text = _text(value)
    if not text:
        return []
    limit = limit or _narration_limit()
    sentences = [
        item.strip()
        for item in re.findall(r".*?[。！？；，、：.!?;,:\n]|.+$", text, flags=re.DOTALL)
        if item.strip()
    ]
    pieces: list[str] = []
    for sentence in sentences:
        while len(sentence) > limit:
            cut = limit
            # Avoid cutting in the middle of ASCII identifiers such as GLM-5.2.
            while (
                cut > max(1, limit // 2)
                and cut < len(sentence)
                and sentence[cut - 1].isascii()
                and sentence[cut - 1].isalnum()
                and sentence[cut].isascii()
                and sentence[cut].isalnum()
            ):
                cut -= 1
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            pieces.append(sentence)
    chunks: list[str] = []
    current = ""
    for sentence in pieces:
        if current and len(current) + len(sentence) > limit:
            chunks.append(current)
            current = sentence
        else:
            current += sentence
    if current:
        chunks.append(current)
    return chunks


def _uses_technical_visuals(section: str, text: str) -> bool:
    if section != "核心机制":
        return False
    keywords = (
        "算法", "模型", "架构", "矩阵", "参数", "token", "attention", "神经网络", "量化", "比特",
        "数据流", "训练", "推理", "计算", "层", "节点", "编码", "解码", "散度", "损失函数",
    )
    lowered = text.casefold()
    return any(keyword.casefold() in lowered for keyword in keywords)


def _scene_prompt(title: str, section: str, narration: str, technical: bool) -> str:
    style = (
        "9:16 vertical single-news AI documentary, high production value, smooth controlled camera motion, "
        "visuals must directly support the supplied research guidance, no invented claims, no watermark, no logo, "
        "no captions, no readable text, no platform interface. "
    )
    if technical:
        visual = (
            "Use an explanatory near-black technical animation with precise white translucent structures and warm "
            "yellow highlights. Use matrices, numeric blocks, model layers, tokens, nodes, arrows or connections only "
            "when they clarify the mechanism described by the research. Animate the causal process step by step. "
        )
    else:
        visual = (
            "Use a concrete news-documentary visual treatment appropriate to this exact content: realistic product, "
            "device, laboratory, people, environment, restrained data metaphor or interface-like composition as relevant. "
            "Do not add decorative neural-network imagery when the content is not explaining an algorithm. "
        )
    return (
        f"{style}{visual}News topic: {title}. Section: {section}. "
        f"Research guidance and intended Mandarin narration: {narration} "
        "Create one coherent scene that visually communicates this guidance. Use calm Mandarin technology-news voiceover "
        "when audio generation is supported; keep music subtle beneath speech."
    )


def _intro_scene() -> VideoScene:
    common = (
        "9:16 vertical cinematic AI technology documentary, clean composition, realistic lighting, "
        "high production value, smooth controlled camera motion, no watermark, no logo, no captions, "
        "no readable text, no platform interface. "
    )
    return VideoScene(
        1,
        "片头",
        "建立栏目识别",
        "今日AI看点。",
        common + "Pure black background with a clean central area reserved for the post-production title 今日AI看点, subtle fade in and restrained electronic pulse.",
        4,
    )


def _renumber(scenes: list[VideoScene]) -> list[VideoScene]:
    return [VideoScene(index, scene.name, scene.purpose, scene.narration, scene.prompt, scene.duration)
            for index, scene in enumerate(scenes, 1)]


def _ensure_scene_bounds(scenes: list[VideoScene], maximum: int) -> list[VideoScene]:
    """Keep a useful story arc while enforcing the public scene-count contract."""
    if len(scenes) > maximum:
        scenes = scenes[: maximum - 1] + [scenes[-1]]
    while len(scenes) < MIN_VIDEO_SCENES:
        candidates = [(len(scene.narration), index) for index, scene in enumerate(scenes) if scene.name != "片头"]
        if not candidates:
            raise ValueError("研究报告没有足够内容生成视频场景。")
        _, index = max(candidates)
        scene = scenes[index]
        text = scene.narration.strip()
        if len(text) >= 24:
            cut = max(1, len(text) // 2)
            left, right = text[:cut].strip(), text[cut:].strip()
        else:
            left = right = text
        scenes[index:index + 1] = [
            VideoScene(0, f"{scene.name}-1", scene.purpose, left or text, scene.prompt),
            VideoScene(0, f"{scene.name}-2", f"补充{scene.purpose}", right or text, scene.prompt),
        ]
    return _renumber(scenes)


def _truncate_for_duration(text: str, duration: int, chars_per_minute: int) -> str:
    limit = max(1, math.floor(duration * chars_per_minute / 60))
    if len(text) <= limit:
        return text
    candidate = text[:limit]
    punctuation = max(candidate.rfind(mark) for mark in "。！？；.!?;")
    if punctuation >= max(8, limit // 2):
        candidate = candidate[:punctuation + 1]
    candidate = candidate.rstrip("，、：,: ")
    if not candidate.endswith(tuple("。！？.!?")):
        candidate = candidate[: max(0, limit - 1)].rstrip() + "。"
    return candidate


def _apply_dynamic_durations(scenes: list[VideoScene]) -> list[VideoScene]:
    """Fit generated plans into 60-150 seconds with per-scene durations."""
    chars_per_minute = max(60, int(os.getenv("VIDEO_NARRATION_CHARS_PER_MINUTE", "250")))
    estimated = math.ceil(sum(len(scene.narration) for scene in scenes) * 60 / chars_per_minute) + 4
    target = min(TARGET_MAX_VIDEO_SECONDS, max(MIN_VIDEO_SECONDS, estimated))
    target = min(target, 4 + (len(scenes) - 1) * MAX_SCENE_SECONDS)
    target = max(target, 4 + (len(scenes) - 1) * MIN_SCENE_SECONDS)
    remaining = target - 4
    content_count = max(1, len(scenes) - 1)
    base, extra = divmod(remaining, content_count)
    durations = [4] + [base + (1 if index < extra else 0) for index in range(content_count)]
    timed: list[VideoScene] = []
    for scene, duration in zip(scenes, durations):
        duration = min(MAX_SCENE_SECONDS, max(MIN_SCENE_SECONDS, duration))
        narration = scene.narration if scene.name == "片头" else _truncate_for_duration(
            scene.narration, duration, chars_per_minute
        )
        technical = _uses_technical_visuals(scene.name.split("-")[0], narration)
        prompt = scene.prompt if scene.name == "片头" else _scene_prompt(
            _prompt_title(scene.prompt), scene.name.split("-")[0], narration, technical
        )
        timed.append(VideoScene(scene.index, scene.name, scene.purpose, narration, prompt, duration))
    if len(timed) > 1:
        last = timed[-1]
        timed[-1] = VideoScene(
            last.index, last.name, last.purpose, last.narration,
            last.prompt + " Calm confident ending, fade to black.", last.duration,
        )
    return timed


def _prompt_title(prompt: str) -> str:
    match = re.search(r"News topic: (.*?)\. Section:", prompt)
    return match.group(1) if match else "AI新闻"


def build_scenes_from_script(document: dict[str, Any], script: ConciseVideoScript) -> list[VideoScene]:
    task = document.get("task") or {}
    title = _text(task.get("requested_title") or document.get("title") or script.title or "AI新闻")
    scenes = [_intro_scene()]
    for planned in script.scenes:
        technical = _uses_technical_visuals(planned.section, planned.narration)
        scenes.append(VideoScene(
            len(scenes) + 1,
            planned.section,
            planned.purpose,
            planned.narration,
            _scene_prompt(title, planned.section, planned.narration, technical),
        ))
    if len(scenes) == 1:
        raise ValueError("精简视频脚本没有生成任何实质内容场景。")
    scenes[-1] = VideoScene(
        scenes[-1].index,
        scenes[-1].name,
        scenes[-1].purpose,
        scenes[-1].narration,
        scenes[-1].prompt + " Calm confident ending, fade to black.",
    )
    return _apply_dynamic_durations(_ensure_scene_bounds(scenes, MAX_CONCISE_VIDEO_SCENES))


def build_scenes(document: dict[str, Any]) -> list[VideoScene]:
    research = document.get("research") or {}
    task = document.get("task") or {}
    title = _text(task.get("requested_title") or document.get("title") or "AI新闻")
    scenes = [_intro_scene()]

    sections = [
        ("结论钩子", "先给出研究报告的核心结论", "one_sentence_summary"),
        ("事件说明", "说明发生了什么", "event"),
        ("背景", "补充理解新闻所需的背景", "background"),
        ("核心机制", "解释报告中实际存在的机制或工作方式", "core_mechanism"),
        ("为什么重要", "说明现实意义", "why_it_matters"),
        ("潜在影响", "说明可能产生的后续影响", "potential_impact"),
        ("限制与争议", "说明报告中的边界和不确定性", "controversies_and_uncertainties"),
    ]
    for section, purpose, key in sections:
        narration = _text(research.get(key))
        if narration:
            name = section
            technical = _uses_technical_visuals(section, narration)
            scenes.append(VideoScene(
                len(scenes) + 1,
                name,
                purpose,
                narration,
                _scene_prompt(title, section, narration, technical),
            ))

    for item in (research.get("video_key_points") or [])[: MAX_FULL_VIDEO_SCENES]:
        narration = _text(item)
        if narration:
            evidence_number = len([s for s in scenes if s.name.startswith('证据与演示')]) + 1
            scenes.append(VideoScene(
                len(scenes) + 1,
                f"证据与演示-{evidence_number}",
                "展示研究报告明确建议的视频证据或演示",
                narration,
                _scene_prompt(title, "证据与演示", narration, False),
            ))

    conclusion = _text(research.get("one_sentence_summary"))
    if conclusion:
        narration = conclusion
        name = "结论"
        ending = " Calm confident ending, fade to black."
        scenes.append(VideoScene(
            len(scenes) + 1,
            name,
            "回到报告核心结论并收束",
            narration,
            _scene_prompt(title, "结论", narration, False) + ending,
        ))
    if len(scenes) == 1:
        raise ValueError("研究报告没有可用于生成视频的内容字段。")
    return _apply_dynamic_durations(_ensure_scene_bounds(scenes, MAX_FULL_VIDEO_SCENES))


class VideoScriptPlanner:
    def __init__(self, api_key: str, model: str, base_url: str):
        if not api_key:
            raise RuntimeError("精简视频脚本需要 OPENROUTER_API_KEY，请检查 secrets/.env。")
        if not model:
            raise RuntimeError("尚未配置可用于视频脚本精简的文本模型。")
        self.model = model
        self.client = OpenAI(api_key=api_key, base_url=base_url, max_retries=2, timeout=180)

    def create(
        self,
        document: dict[str, Any],
        min_scenes: int,
        max_scenes: int,
        max_chars_per_scene: int,
        target_seconds: int,
        source_scenes: list[dict[str, Any]] | None = None,
    ) -> ConciseVideoScript:
        schema = ConciseVideoScript.model_json_schema()
        report: dict[str, Any] = {"title": (document.get("task") or {}).get("requested_title", "")}
        if source_scenes is None:
            report["research"] = document.get("research") or {}
            source_label = "研究报告"
        else:
            report["confirmed_scenes"] = source_scenes
            source_label = "人工确认后的完整视频场景脚本"
        correction = ""
        for attempt in range(2):
            prompt = f"""将下面的中文 AI 新闻研究报告改写为单条新闻深度解读视频脚本。

目标成片时长：约 {target_seconds} 秒。
实质内容场景为 {min_scenes}–{max_scenes} 个（不要生成片头）。
每个场景的 narration 最多 {max_chars_per_scene} 个字符，包含中英文、数字和标点。

要求：
1. 只能使用报告中已有的事实、数字和边界，不得补充或猜测新信息。
2. 不要把原报告逐段截断；应重写成简洁、连贯、可直接朗读的中文口播稿。
3. 优先保留核心结论、关键数字、事件、机制、重要性和不确定性；背景和潜在影响可视内容取舍。
4. 第一个场景应是结论钩子，最后一个场景应是结论。
5. 机制解释使用“核心机制”分类；不要在非技术段落强行添加算法元素。
6. purpose 用一句简短中文说明该场景的叙事作用。
{correction}
输入内容（{source_label}）：
{json.dumps(report, ensure_ascii=False)}
"""
            try:
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": "你是严谨的中文科技视频编辑。只返回符合 JSON Schema 的内容。"},
                        {"role": "user", "content": prompt},
                    ],
                    response_format={
                        "type": "json_schema",
                        "json_schema": {"name": "concise_video_script", "strict": True, "schema": schema},
                    },
                )
            except AuthenticationError as exc:
                raise RuntimeError("视频脚本精简模型的 API Key 无效，请检查 secrets/.env。") from exc
            except RateLimitError as exc:
                raise RuntimeError("视频脚本精简请求被限流或账户余额不足。") from exc
            except APIStatusError as exc:
                raise RuntimeError(f"视频脚本精简请求失败（HTTP {exc.status_code}）。") from exc
            raw = (response.choices[0].message.content or "").strip()
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if not match:
                correction = "上一次输出不是可解析的 JSON，请严格重新输出。"
                continue
            try:
                script = ConciseVideoScript.model_validate_json(match.group(0))
                self._validate(script, min_scenes, max_scenes, max_chars_per_scene)
                return script
            except ValueError as exc:
                correction = f"上一次输出超出约束：{str(exc)[:300]}。请改写后重新输出。"
        raise ValueError("视频脚本精简模型连续两次未满足场景数或字数限制。")

    @staticmethod
    def _validate(
        script: ConciseVideoScript, min_scenes: int, max_scenes: int, max_chars_per_scene: int
    ) -> None:
        if len(script.scenes) < min_scenes:
            raise ValueError(f"生成了 {len(script.scenes)} 个场景，下限为 {min_scenes}")
        if len(script.scenes) > max_scenes:
            raise ValueError(f"生成了 {len(script.scenes)} 个场景，上限为 {max_scenes}")
        for index, scene in enumerate(script.scenes, 1):
            if len(scene.narration) > max_chars_per_scene:
                raise ValueError(
                    f"第 {index} 个场景有 {len(scene.narration)} 个字符，上限为 {max_chars_per_scene}"
                )
        if script.scenes[0].section != "结论钩子" or script.scenes[-1].section != "结论":
            raise ValueError("脚本必须以结论钩子开场，并以结论收束")


def _concise_script_fingerprint(
    document: dict[str, Any], model: str, target_seconds: int, chars_per_minute: int,
    source_scenes: list[dict[str, Any]] | None = None,
) -> str:
    payload = {
        "research": document.get("research") or {},
        "model": model,
        "target_seconds": target_seconds,
        "timing_mode": "dynamic-v1",
        "chars_per_minute": chars_per_minute,
        "source_scenes": source_scenes,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_or_create_concise_script(
    document: dict[str, Any], output_dir: Path, source_scenes: list[dict[str, Any]] | None = None
) -> tuple[ConciseVideoScript, Path]:
    chars_per_minute = max(60, int(os.getenv("VIDEO_NARRATION_CHARS_PER_MINUTE", "250")))
    target_seconds = min(
        TARGET_MAX_VIDEO_SECONDS,
        max(MIN_VIDEO_SECONDS, int(os.getenv("VIDEO_SCRIPT_TARGET_SECONDS", "80"))),
    )
    min_scenes = MIN_VIDEO_SCENES - 1  # Title card is added locally.
    max_scenes = MAX_CONCISE_VIDEO_SCENES - 1
    max_chars = max(1, math.floor(MAX_SCENE_SECONDS * chars_per_minute / 60))
    model = os.getenv("VIDEO_SCRIPT_MODEL") or os.getenv("OPENROUTER_MODEL", "x-ai/grok-4.5")
    fingerprint = _concise_script_fingerprint(
        document, model, target_seconds, chars_per_minute, source_scenes
    )
    cache_path = inside_root(output_dir / "video_script_concise.json")
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("fingerprint") == fingerprint:
                script = ConciseVideoScript.model_validate(cached.get("script"))
                VideoScriptPlanner._validate(script, min_scenes, max_scenes, max_chars)
                return script, cache_path
        except (ValueError, TypeError, json.JSONDecodeError):
            pass
    planner = VideoScriptPlanner(
        os.getenv("VIDEO_SCRIPT_API_KEY") or os.getenv("OPENROUTER_API_KEY", ""),
        model,
        os.getenv("VIDEO_SCRIPT_BASE_URL") or os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
    )
    if source_scenes is None:
        script = planner.create(document, min_scenes, max_scenes, max_chars, target_seconds)
    else:
        script = planner.create(
            document, min_scenes, max_scenes, max_chars, target_seconds, source_scenes=source_scenes
        )
    payload = {
        "fingerprint": fingerprint,
        "mode": "concise",
        "target_seconds": target_seconds,
        "scene_duration": "dynamic",
        "narration_chars_per_minute": chars_per_minute,
        "model": model,
        "script": script.model_dump(mode="json"),
    }
    temporary = cache_path.with_suffix(".json.part")
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(cache_path)
    finally:
        temporary.unlink(missing_ok=True)
    return script, cache_path


class OpenRouterVideoClient:
    def __init__(self, api_key: str, base_url: str, model: str, timeout: float = 60.0):
        if not api_key:
            raise RuntimeError("尚未配置 VIDEO_API_KEY。视频生成使用独立凭据，不读取研究模型配置。")
        if not model:
            raise RuntimeError("尚未配置 VIDEO_MODEL。")
        self.model = model
        self.base_url = base_url.rstrip("/")
        parsed_base = urlparse(self.base_url)
        self.base_origin = (parsed_base.scheme.casefold(), parsed_base.netloc.casefold())
        self.client = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=timeout,
            follow_redirects=False,
        )
        # Never attach the OpenRouter credential to provider/CDN download URLs.
        self.download_client = httpx.Client(timeout=timeout, follow_redirects=True)

    def _is_api_url(self, url: str) -> bool:
        parsed = urlparse(url)
        return (parsed.scheme.casefold(), parsed.netloc.casefold()) == self.base_origin

    def _api_get(self, url: str) -> httpx.Response:
        if not self._is_api_url(url):
            raise RuntimeError(f"拒绝向视频 API 域名之外发送鉴权头：{urlparse(url).netloc}")
        return self.client.get(url)

    def _download(self, url: str, authenticated: bool = False) -> bytes:
        if authenticated:
            response = self._api_get(url)
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise RuntimeError("视频下载重定向缺少 Location 响应头。")
                response = self.download_client.get(urljoin(url, location))
        else:
            response = self.download_client.get(url)
        response.raise_for_status()
        return response.content

    @staticmethod
    def _validate_capabilities(
        model: dict[str, Any], duration: int, resolution: str, aspect_ratio: str
    ) -> None:
        checks = (
            ("supported_durations", duration, "时长"),
            ("supported_resolutions", resolution, "分辨率"),
            ("supported_aspect_ratios", aspect_ratio, "画幅"),
        )
        for field, requested, label in checks:
            supported = model.get(field)
            if supported and requested not in supported:
                raise ValueError(
                    f"视频模型 {model.get('id')} 不支持{label} {requested}；支持值：{', '.join(map(str, supported))}。"
                )

    def _preflight(self, duration: int, resolution: str, aspect_ratio: str) -> None:
        try:
            response = self._api_get(f"{self.base_url}/videos/models")
            response.raise_for_status()
            models = response.json().get("data", [])
        except (httpx.HTTPError, ValueError, KeyError):
            # Model discovery is advisory. Do not block generation when this
            # public endpoint is temporarily unavailable.
            return
        model = next((item for item in models if item.get("id") == self.model), None)
        if model is None:
            raise ValueError(f"OpenRouter 视频模型列表中不存在 {self.model}，请检查 VIDEO_MODEL。")
        self._validate_capabilities(model, duration, resolution, aspect_ratio)

    def submit(self, prompt: str, duration: int, resolution: str, aspect_ratio: str) -> dict[str, Any]:
        self._preflight(duration, resolution, aspect_ratio)
        response = self.client.post(
            f"{self.base_url}/videos",
            json={
                "model": self.model,
                "prompt": prompt,
                "duration": duration,
                "resolution": resolution,
                "aspect_ratio": aspect_ratio,
                "generate_audio": True,
            },
        )
        if response.is_error:
            try:
                detail = json.dumps(response.json(), ensure_ascii=False)
            except ValueError:
                detail = response.text
            raise RuntimeError(
                f"OpenRouter 视频请求失败（HTTP {response.status_code}）：{detail[:2000]}"
            )
        job = response.json()
        if not job.get("id"):
            raise RuntimeError("OpenRouter 视频请求已接受，但响应中缺少任务 ID。")
        polling_url = job.get("polling_url") or f"{self.base_url}/videos/{job['id']}"
        if polling_url.startswith("/"):
            polling_url = f"{self.base_url}{polling_url.removeprefix('/api/v1')}"
        return {"id": job["id"], "polling_url": polling_url, "status": "submitted"}

    def poll(
        self, job: dict[str, Any], on_status: Callable[[str], None] | None = None
    ) -> bytes:
        polling_url = str(job.get("polling_url") or f"{self.base_url}/videos/{job['id']}")
        interval = int(os.getenv("VIDEO_POLL_INTERVAL_SECONDS", "30"))
        deadline = time.monotonic() + int(os.getenv("VIDEO_JOB_TIMEOUT_SECONDS", "1800"))
        retries = max(0, int(os.getenv("VIDEO_NETWORK_RETRIES", "5")))
        consecutive_errors = 0
        while time.monotonic() < deadline:
            time.sleep(max(interval, 5))
            try:
                status_response = self._api_get(polling_url)
                status_response.raise_for_status()
                status = status_response.json()
                consecutive_errors = 0
            except (httpx.TransportError, httpx.TimeoutException):
                consecutive_errors += 1
                if on_status:
                    on_status(f"network_retry_{consecutive_errors}")
                if consecutive_errors > retries:
                    raise
                continue
            if status.get("status") == "failed":
                if on_status:
                    on_status("provider_failed")
                raise RuntimeError(f"视频生成失败：{status.get('error', '未知错误')}")
            if status.get("status") == "completed":
                if on_status:
                    on_status("completed_remote")
                urls = status.get("unsigned_urls") or []
                content_url = urls[0] if urls else f"{self.base_url}/videos/{job['id']}/content"
                # OpenRouter may put its own authenticated /content endpoint
                # inside `unsigned_urls`. Decide from the origin, not the field
                # name: same-origin URLs require the API key; provider/CDN URLs
                # must never receive it.
                return self._download(content_url, authenticated=self._is_api_url(content_url))
            if on_status:
                on_status(str(status.get("status") or "polling"))
        raise TimeoutError(f"视频任务 {job.get('id')} 超过等待时间。")

    def generate(self, prompt: str, duration: int, resolution: str, aspect_ratio: str) -> bytes:
        return self.poll(self.submit(prompt, duration, resolution, aspect_ratio))


def _output_directory(document: dict[str, Any]) -> Path:
    task = document["task"]
    return workspace_path(
        "data", "videos", task["requested_date"], slugify(task["requested_title"]), f'v{int(task.get("version", 1)):03d}',
        create_dir=True,
    )


def write_plan(
    document: dict[str, Any],
    scenes: list[VideoScene],
    output_dir: Path,
    test_mode: bool = False,
    script_mode: str = "concise",
    script_path: Path | None = None,
    filename: str | None = None,
) -> Path:
    total_duration = sum(scene.duration for scene in scenes)
    if not test_mode and not MIN_VIDEO_SECONDS <= total_duration <= HARD_MAX_VIDEO_SECONDS:
        raise ValueError(
            f"视频总时长为 {total_duration} 秒，必须在 {MIN_VIDEO_SECONDS}–{HARD_MAX_VIDEO_SECONDS} 秒之间。"
        )
    plan = {
        "source_task": document["task"],
        "style_guide": str(workspace_path("docs", "video_style_guide.md").relative_to(ROOT)),
        "video": {
            "model": os.getenv("VIDEO_MODEL", ""),
            "aspect_ratio": os.getenv("VIDEO_ASPECT_RATIO", "9:16"),
            "resolution": os.getenv("VIDEO_RESOLUTION", "1080p"),
            "scene_duration": "dynamic",
            "total_duration_seconds": total_duration,
            "narration_chars_per_minute": int(os.getenv("VIDEO_NARRATION_CHARS_PER_MINUTE", "250")),
            "script_mode": script_mode,
            "script_target_seconds": int(os.getenv("VIDEO_SCRIPT_TARGET_SECONDS", "80")),
            "script_path": str(script_path.relative_to(ROOT)) if script_path else None,
            "generate_audio": True,
            "test_mode": test_mode,
        },
        "scenes": [asdict(scene) for scene in scenes],
    }
    default_filename = "generation_plan_test.json" if test_mode else "generation_plan.json"
    path = inside_root(output_dir / (filename or default_filename))
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _concat_clips(clips: list[Path], output: Path) -> None:
    if not clips:
        raise ValueError("没有可合并的视频片段。")
    try:
        import imageio_ffmpeg
    except ImportError as exc:
        raise RuntimeError("缺少 imageio-ffmpeg，请重新运行 scripts/setup.ps1。") from exc
    concat_file = output.parent / "clips.txt"
    concat_file.write_text("".join(f"file '{clip.as_posix()}'\n" for clip in clips), encoding="utf-8")
    command = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file),
        "-c", "copy", str(output),
    ]
    completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if completed.returncode != 0:
        raise RuntimeError(f"视频片段合并失败：{completed.stderr[-1000:]}")


def _is_valid_video_clip(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        import imageio_ffmpeg
    except ImportError as exc:
        raise RuntimeError("缺少 imageio-ffmpeg，请重新运行 scripts/setup.ps1。") from exc
    completed = subprocess.run(
        [
            imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-xerror", "-i", str(path),
            "-map", "0:v:0", "-f", "null", os.devnull,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return completed.returncode == 0


def _write_validated_clip(path: Path, content: bytes) -> None:
    temporary = path.with_suffix(path.suffix + ".part")
    try:
        temporary.write_bytes(content)
        if not _is_valid_video_clip(temporary):
            raise RuntimeError(f"视频模型返回的片段无法解码：{path.name}")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _execute_scenes(
    scenes: list[VideoScene],
    output_dir: Path,
    variant: str,
    progress_callback: Callable[[int, int], None] | None = None,
    legacy_names: bool = False,
) -> Path:
    client = OpenRouterVideoClient(
        os.getenv("VIDEO_API_KEY", ""),
        os.getenv("VIDEO_BASE_URL", "https://openrouter.ai/api/v1"),
        os.getenv("VIDEO_MODEL", ""),
    )
    resolution = os.getenv("VIDEO_RESOLUTION", "1080p")
    aspect_ratio = os.getenv("VIDEO_ASPECT_RATIO", "9:16")
    if legacy_names:
        clips_name = "test-clips" if variant == "test" else "clips"
        final_name = "test-preview.mp4" if variant == "test" else "final.mp4"
    else:
        clips_name = f"clips-{variant}"
        final_name = f"final-{variant}.mp4"
    clips_dir = inside_root(output_dir / clips_name)
    clips_dir.mkdir(parents=True, exist_ok=True)
    state_path = inside_root(output_dir / f"video_execution_{variant}.json")
    try:
        execution = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    except (json.JSONDecodeError, OSError):
        execution = {}
    if not execution:
        execution = {"version": 1, "model": client.model, "scenes": {}}
    execution.setdefault("models_used", [])
    if client.model not in execution["models_used"]:
        execution["models_used"].append(client.model)
    execution.setdefault("scenes", {})

    def save_execution() -> None:
        temporary = state_path.with_suffix(state_path.suffix + ".part")
        try:
            temporary.write_text(json.dumps(execution, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(state_path)
        finally:
            temporary.unlink(missing_ok=True)

    clips: list[Path] = []
    total = len(scenes)
    for position, scene in enumerate(scenes, 1):
        prompt_hash = hashlib.sha256(f"{scene.duration}\0{scene.prompt}".encode("utf-8")).hexdigest()[:10]
        state_key = f"{scene.index:03d}-{prompt_hash}"
        clip = inside_root(clips_dir / f"{scene.index:02d}-{slugify(scene.name)}-{prompt_hash}.mp4")
        if clip.exists() and not _is_valid_video_clip(clip):
            clip.unlink()
        if not clip.exists():
            entry = execution["scenes"].get(state_key) or {}
            if entry.get("id") and entry.get("status") != "provider_failed":
                job = {"id": entry["id"], "polling_url": entry.get("polling_url")}
            else:
                job = client.submit(scene.prompt, scene.duration, resolution, aspect_ratio)
                entry = {
                    **job,
                    "model": client.model,
                    "scene_index": scene.index,
                    "duration": scene.duration,
                    "clip": str(clip.relative_to(ROOT)),
                }
                execution["scenes"][state_key] = entry
                save_execution()

            def record_status(status: str) -> None:
                entry["status"] = status
                save_execution()

            content = client.poll(job, on_status=record_status)
            _write_validated_clip(clip, content)
            entry["status"] = "completed"
            save_execution()
        else:
            entry = execution["scenes"].setdefault(state_key, {})
            entry["status"] = "completed"
            entry["clip"] = str(clip.relative_to(ROOT))
            save_execution()
        clips.append(clip)
        if progress_callback:
            progress_callback(position, total)
    final_path = inside_root(output_dir / final_name)
    _concat_clips(clips, final_path)
    return final_path


def execute_saved_plan(
    plan_path: Path,
    progress_callback: Callable[[int, int], None] | None = None,
) -> Path:
    """Generate a video from the exact user-reviewed scenes saved in a plan."""
    plan_path = inside_root(plan_path)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    scenes = [VideoScene(**item) for item in plan.get("scenes", [])]
    if not scenes:
        raise ValueError("视频场景计划为空。")
    output_dir = _output_directory({"task": plan["source_task"]})
    mode = str((plan.get("video") or {}).get("script_mode") or "full")
    if mode not in {"full", "concise"}:
        raise ValueError("已保存计划的视频脚本模式无效。")
    return _execute_scenes(scenes, output_dir, mode, progress_callback=progress_callback)


def generate_from_report(
    report_path: Path,
    execute: bool = False,
    test_mode: bool = False,
    script_mode: str | None = None,
) -> tuple[Path, Path | None]:
    report_path = inside_root(report_path)
    document = json.loads(report_path.read_text(encoding="utf-8"))
    output_dir = _output_directory(document)
    mode = (script_mode or os.getenv("VIDEO_SCRIPT_MODE", "concise")).strip().casefold()
    if mode not in {"concise", "full"}:
        raise ValueError("VIDEO_SCRIPT_MODE 只能是 concise 或 full。")
    script_path = None
    if mode == "concise":
        script, script_path = load_or_create_concise_script(document, output_dir)
        scenes = build_scenes_from_script(document, script)
    else:
        scenes = build_scenes(document)
    if test_mode:
        # The title card alone does not reveal the generated visual quality.
        # Use the first substantive scene as a low-cost end-to-end test.
        scenes = [next((scene for scene in scenes if scene.name != "片头"), scenes[0])]
    plan_path = write_plan(
        document, scenes, output_dir, test_mode=test_mode, script_mode=mode, script_path=script_path
    )
    if not execute:
        return plan_path, None

    final_path = _execute_scenes(
        scenes, output_dir, "test" if test_mode else "default", legacy_names=True
    )
    return plan_path, final_path


def main() -> None:
    configure_process_environment()
    load_dotenv(workspace_path("secrets", ".env"), encoding="utf-8")
    parser = argparse.ArgumentParser(description="根据研究报告创建深度解读视频计划，并可调用独立视频模型生成视频。")
    parser.add_argument("report", type=Path, help="data/research 下的 research.json 路径")
    parser.add_argument("--execute", action="store_true", help="实际提交付费视频生成任务；默认只写计划")
    parser.add_argument("--test", action="store_true", help="低成本测试模式：只生成第一个实质内容场景")
    args = parser.parse_args()
    plan, video = generate_from_report(args.report, execute=args.execute, test_mode=args.test)
    print(f"生成计划：{plan}")
    if video:
        print(f"最终视频：{video}")
    else:
        print("当前为计划模式，未调用视频模型、未产生视频生成费用。")


if __name__ == "__main__":
    main()
