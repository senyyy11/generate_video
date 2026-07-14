import json

import httpx
import pytest

from app.video_generation import OpenRouterVideoClient, build_scenes, generate_from_report


def sample_document():
    return {
        "task": {"requested_date": "2026-06-20", "requested_title": "Test AI news", "version": 1},
        "research": {
            "one_sentence_summary": "一句话摘要",
            "event": "事件内容",
            "background": "背景内容",
            "core_mechanism": "核心机制",
            "why_it_matters": "重要性",
            "potential_impact": "潜在影响",
            "controversies_and_uncertainties": "限制与争议",
            "video_key_points": ["产品运行演示"],
        },
    }


def test_build_scenes_covers_deep_dive_structure():
    scenes = build_scenes(sample_document())
    names = [scene.name for scene in scenes]
    assert names[0] == "片头"
    assert "核心机制" in names
    assert "限制与争议" in names
    assert "证据与演示-1" in names
    assert names[-1].startswith("结论")
    assert all("no watermark" in scene.prompt for scene in scenes)
    assert all("GLM" not in scene.prompt for scene in scenes)


def test_scenes_skip_missing_sections_and_technical_style_is_contextual():
    document = sample_document()
    document["research"] = {"event": "一家企业发布了新的办公助手。", "why_it_matters": "它可以减少重复劳动。"}
    scenes = build_scenes(document)
    names = [scene.name for scene in scenes]
    assert len(names) == 7
    assert names[0] == "片头"
    assert any(name.startswith("事件说明") for name in names)
    assert any(name.startswith("为什么重要") for name in names)
    assert all("matrices, numeric blocks" not in scene.prompt for scene in scenes)


def test_plan_mode_never_calls_video_api(tmp_path, monkeypatch):
    from app import video_generation as module

    report = module.workspace_path("tmp", "test-video-report.json")
    report.write_text(json.dumps(sample_document(), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("VIDEO_MODEL", "test/video-model")
    monkeypatch.setenv("VIDEO_SCRIPT_MODE", "full")
    plan_path, video_path = generate_from_report(report, execute=False)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    assert video_path is None
    assert plan["video"]["model"] == "test/video-model"
    assert len(plan["scenes"]) == len(build_scenes(sample_document()))


def test_test_mode_keeps_only_one_substantive_scene(monkeypatch):
    from app import video_generation as module

    report = module.workspace_path("tmp", "test-video-preview-report.json")
    report.write_text(json.dumps(sample_document(), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("VIDEO_MODEL", "test/video-model")
    monkeypatch.setenv("VIDEO_SCRIPT_MODE", "full")
    plan_path, video_path = generate_from_report(report, execute=False, test_mode=True)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    assert video_path is None
    assert plan_path.name == "generation_plan_test.json"
    assert plan["video"]["test_mode"] is True
    assert len(plan["scenes"]) == 1
    assert plan["scenes"][0]["name"] == "结论钩子"


def test_video_capability_validation_reports_supported_values():
    model = {
        "id": "x-ai/grok-imagine-video",
        "supported_durations": list(range(1, 16)),
        "supported_resolutions": ["480p", "720p"],
        "supported_aspect_ratios": ["16:9", "9:16"],
    }
    OpenRouterVideoClient._validate_capabilities(model, 8, "720p", "9:16")
    try:
        OpenRouterVideoClient._validate_capabilities(model, 8, "1080p", "9:16")
    except ValueError as exc:
        assert "480p, 720p" in str(exc)
    else:
        raise AssertionError("Unsupported resolution should fail preflight validation")


def test_narration_is_split_by_duration_and_speaking_rate(monkeypatch):
    from app import video_generation as module

    monkeypatch.setenv("VIDEO_SCENE_DURATION", "8")
    monkeypatch.setenv("VIDEO_NARRATION_CHARS_PER_MINUTE", "240")
    source = "这是一段没有标点的很长中文旁白" * 5
    chunks = module._split_narration(source)
    assert all(0 < len(chunk) <= 32 for chunk in chunks)
    assert "".join(chunks) == source

    document = sample_document()
    long_text = "这是用于验证所有场景入口的较长旁白" * 5
    document["research"]["one_sentence_summary"] = long_text
    document["research"]["video_key_points"] = [long_text]
    scenes = build_scenes(document)
    assert all(
        len(scene.narration) <= scene.duration * 240 // 60 + 1
        for scene in scenes if scene.name != "片头"
    )


def test_long_research_is_bounded_to_dynamic_60_to_150_second_plan():
    document = sample_document()
    long_text = "这是用于检验长篇联网研究场景规划的完整中文内容。" * 300
    for key in (
        "one_sentence_summary", "event", "background", "core_mechanism",
        "why_it_matters", "potential_impact", "controversies_and_uncertainties",
    ):
        document["research"][key] = long_text
    document["research"]["video_key_points"] = [long_text] * 80
    scenes = build_scenes(document)
    assert 7 <= len(scenes) <= 30
    assert 60 <= sum(scene.duration for scene in scenes) <= 150
    assert len({scene.duration for scene in scenes}) > 1
    assert all(1 <= scene.duration <= 15 for scene in scenes)


def test_unsigned_video_download_never_uses_api_authorization():
    seen_headers = []

    def download_handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers)
        return httpx.Response(200, content=b"video")

    client = OpenRouterVideoClient("secret", "https://openrouter.ai/api/v1", "test/model")
    client.client.close()
    client.download_client.close()
    client.client = httpx.Client(
        headers={"Authorization": "Bearer secret"},
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
    )
    client.download_client = httpx.Client(transport=httpx.MockTransport(download_handler))
    try:
        assert client._download("https://provider-cdn.example/video.mp4") == b"video"
        assert "authorization" not in seen_headers[0]
        with pytest.raises(RuntimeError, match="拒绝"):
            client._api_get("https://provider-cdn.example/status")
    finally:
        client.client.close()
        client.download_client.close()


def test_openrouter_content_url_uses_api_authorization():
    seen_headers = []

    def api_handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers)
        return httpx.Response(200, content=b"video")

    client = OpenRouterVideoClient("secret", "https://openrouter.ai/api/v1", "test/model")
    client.client.close()
    client.download_client.close()
    client.client = httpx.Client(
        headers={"Authorization": "Bearer secret"},
        transport=httpx.MockTransport(api_handler),
    )
    client.download_client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
    )
    try:
        content_url = "https://openrouter.ai/api/v1/videos/job-1/content?index=0"
        assert client._download(content_url, authenticated=client._is_api_url(content_url)) == b"video"
        assert seen_headers[0]["authorization"] == "Bearer secret"
    finally:
        client.client.close()
        client.download_client.close()


def test_validated_clip_uses_temporary_file_and_rejects_damage(tmp_path, monkeypatch):
    from app import video_generation as module

    output = tmp_path / "scene.mp4"
    monkeypatch.setattr(module, "_is_valid_video_clip", lambda path: path.read_bytes() == b"valid-video")
    module._write_validated_clip(output, b"valid-video")
    assert output.read_bytes() == b"valid-video"
    assert not output.with_suffix(".mp4.part").exists()

    output.unlink()
    with pytest.raises(RuntimeError, match="无法解码"):
        module._write_validated_clip(output, b"damaged")
    assert not output.exists()
    assert not output.with_suffix(".mp4.part").exists()


def test_concise_script_is_bounded_and_cached(monkeypatch):
    from app import video_generation as module

    output_dir = module.workspace_path("tmp", "test-concise-script-cache", create_dir=True)
    cache_path = output_dir / "video_script_concise.json"
    cache_path.unlink(missing_ok=True)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_MODEL", "test/script-model")
    monkeypatch.setenv("VIDEO_SCENE_DURATION", "8")
    monkeypatch.setenv("VIDEO_NARRATION_CHARS_PER_MINUTE", "250")
    monkeypatch.setenv("VIDEO_SCRIPT_TARGET_SECONDS", "80")
    calls = []

    def fake_create(self, document, min_scenes, max_scenes, max_chars_per_scene, target_seconds):
        calls.append((min_scenes, max_scenes, max_chars_per_scene, target_seconds))
        return module.ConciseVideoScript(
            title="Test AI news",
            scenes=[
                {"section": "结论钩子", "purpose": "先给出结论", "narration": "这是核心结论。"},
                {"section": "核心机制", "purpose": "解释技术机制", "narration": "这是核心技术机制。"},
                {"section": "事件说明", "purpose": "说明事件", "narration": "这是事件内容。"},
                {"section": "为什么重要", "purpose": "说明意义", "narration": "这是重要性。"},
                {"section": "限制与争议", "purpose": "说明限制", "narration": "这是限制。"},
                {"section": "结论", "purpose": "收束视频", "narration": "这是最终结论。"},
            ],
        )

    monkeypatch.setattr(module.VideoScriptPlanner, "create", fake_create)
    first, first_path = module.load_or_create_concise_script(sample_document(), output_dir)
    second, second_path = module.load_or_create_concise_script(sample_document(), output_dir)
    assert calls == [(6, 19, 50, 80)]
    assert first == second
    assert first_path == second_path == cache_path
    concise_scenes = module.build_scenes_from_script(sample_document(), first)
    assert len(concise_scenes) == 7
    assert 60 <= sum(scene.duration for scene in concise_scenes) <= 150


def test_generate_plan_accepts_internal_concise_mode(monkeypatch):
    from app import video_generation as module

    report = module.workspace_path("tmp", "test-concise-video-report.json")
    report.write_text(json.dumps(sample_document(), ensure_ascii=False), encoding="utf-8")
    script = module.ConciseVideoScript(
        title="Test AI news",
        scenes=[
            {"section": "结论钩子", "purpose": "开场", "narration": "核心结论。"},
            {"section": "结论", "purpose": "收束", "narration": "最终结论。"},
        ],
    )
    script_path = module.workspace_path("tmp", "video-script-test.json")
    monkeypatch.setattr(module, "load_or_create_concise_script", lambda document, output: (script, script_path))
    plan_path, video_path = generate_from_report(report, execute=False, script_mode="concise")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    assert video_path is None
    assert plan["video"]["script_mode"] == "concise"
    assert plan["video"]["script_path"] == "tmp\\video-script-test.json"
    assert len(plan["scenes"]) == 7
    assert 60 <= plan["video"]["total_duration_seconds"] <= 150
