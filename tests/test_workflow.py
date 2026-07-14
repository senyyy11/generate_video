import json
import uuid

import pytest

from app.db import Database
from app.models import EditableScene, ResearchContent
from app.output import to_markdown
from app.paths import ROOT, workspace_path
from app.workflow import WorkflowService


def research_content(summary: str = "原始结论") -> ResearchContent:
    source = "https://example.com/source"
    source_two = "https://example.org/source"
    return ResearchContent.model_validate({
        "one_sentence_summary": summary,
        "event": "事件内容",
        "background": "背景内容",
        "core_mechanism": "核心机制",
        "why_it_matters": "为什么重要",
        "potential_impact": "潜在影响",
        "controversies_and_uncertainties": "限制与争议",
        "video_key_points": ["要点一"],
        "timeline": ["时间点一"],
        "claims": [{"id": "c1", "text": "可核实结论", "certainty": "confirmed", "source_urls": [source]}],
        "sources": [
            {"title": "来源一", "url": source, "source_type": "primary", "supports": ["c1"]},
            {"title": "来源二", "url": source_two, "source_type": "media", "supports": ["c1"]},
        ],
    })


def workflow_fixture():
    token = uuid.uuid4().hex
    folder = workspace_path("tmp", f"workflow-{token}", create_dir=True)
    database = Database(folder / "test.db")
    task_id = token
    database.create(task_id, "2099-01-01", f"Workflow test {token}", token)
    document = {
        "task": {"id": task_id, "requested_date": "2099-01-01", "requested_title": f"Workflow test {token}", "version": 1},
        "email": {}, "match": {}, "research": research_content().model_dump(mode="json"),
    }
    json_path = folder / "research.json"
    markdown_path = folder / "research.md"
    json_path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    markdown_path.write_text(to_markdown(research_content()), encoding="utf-8")
    database.update(
        task_id, status="completed", stage="completed", progress=100,
        json_path=str(json_path.relative_to(ROOT)), markdown_path=str(markdown_path.relative_to(ROOT)),
    )
    return WorkflowService(database), database, task_id, json_path, markdown_path


def test_research_edits_are_persisted_and_invalidate_downstream_plan():
    workflow, database, task_id, json_path, markdown_path = workflow_fixture()
    edited_markdown = to_markdown(research_content("人工修改后的结论"))
    workflow.save_research(task_id, edited_markdown)
    saved = json.loads(json_path.read_text(encoding="utf-8"))
    task = database.get(task_id)
    assert saved["research"]["one_sentence_summary"] == "人工修改后的结论"
    assert "人工修改后的结论" in markdown_path.read_text(encoding="utf-8")
    assert task["workflow_stage"] == "research_edited"
    assert task["video_plan_path"] is None


def test_incomplete_markdown_warns_but_can_still_create_plan():
    workflow, _, task_id, _, markdown_path = workflow_fixture()
    saved = workflow.save_research(task_id, "# 研究\n\n只有一段不完整内容。")
    assert saved["research_parse_warnings"]
    assert markdown_path.read_text(encoding="utf-8").startswith("# 研究")
    plan = workflow.create_full_plan(task_id)
    assert plan["scenes"]


def test_full_plan_edits_are_saved_as_the_active_generation_input():
    workflow, database, task_id, _, _ = workflow_fixture()
    plan = workflow.create_full_plan(task_id)
    edited = [EditableScene.model_validate(scene) for scene in plan["scenes"]]
    edited[0] = EditableScene.model_validate({
        **plan["scenes"][0], "purpose": "人工确认后的叙事作用", "prompt": "人工确认后的画面提示词",
    })
    saved = workflow.save_plan(task_id, "full", edited)
    task = database.get(task_id)
    assert saved["scenes"][0]["prompt"] == "人工确认后的画面提示词"
    assert task["video_script_mode"] == "full"
    assert task["video_plan_path"].endswith("generation_plan_full.json")


def test_workflow_api_routes_are_exposed():
    from app.main import app
    from fastapi.testclient import TestClient

    paths = app.openapi()["paths"]
    assert "/api/research/{task_id}/document" in paths
    assert "/api/research/{task_id}/video/plan/{mode}" in paths
    assert "/api/research/{task_id}/video/concise" in paths
    assert "/api/research/{task_id}/video/generate" in paths
    assert "/api/research/recent" in paths
    assert "/api/research/{task_id}/video/resume" in paths
    assert "/api/cleanup/candidates" in paths
    assert "/api/cleanup/delete" in paths
    html = TestClient(app).get("/").text
    assert 'id="document-panel"' in html
    assert 'id="scene-panel"' in html
    assert 'id="make-concise"' in html
    assert 'id="back-full"' in html
    assert 'id="generate-video"' in html
    assert 'id="history-list"' in html
    assert 'id="show-main-page"' in html
    assert 'id="show-cleanup-page"' in html
    assert 'id="cleanup-list"' in html


def test_saved_plan_executes_the_exact_reviewed_prompt(monkeypatch):
    from app import video_generation as module

    token = uuid.uuid4().hex
    plan_path = workspace_path("tmp", f"reviewed-plan-{token}.json")
    plan_path.write_text(json.dumps({
        "source_task": {"requested_date": "2099-01-02", "requested_title": f"Reviewed {token}", "version": 1},
        "video": {"script_mode": "full"},
        "scenes": [{"index": 1, "name": "人工场景", "purpose": "测试", "narration": "人工旁白", "prompt": "人工确认后的唯一提示词"}],
    }, ensure_ascii=False), encoding="utf-8")
    prompts = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.model = "test/video-model"

        def submit(self, prompt, duration, resolution, aspect_ratio):
            prompts.append(prompt)
            return {"id": "job-1", "polling_url": "https://example.test/job-1", "status": "submitted"}

        def poll(self, job, on_status=None):
            if on_status:
                on_status("completed_remote")
            return b"clip"

    monkeypatch.setattr(module, "OpenRouterVideoClient", FakeClient)
    monkeypatch.setattr(module, "_write_validated_clip", lambda path, content: path.write_bytes(content))
    monkeypatch.setattr(module, "_concat_clips", lambda clips, output: output.write_bytes(b"final"))
    output = module.execute_saved_plan(plan_path)
    assert prompts == ["人工确认后的唯一提示词"]
    assert output.name == "final-full.mp4"


def test_video_execution_resumes_saved_remote_job_without_resubmitting(monkeypatch):
    from app import video_generation as module

    token = uuid.uuid4().hex
    output_dir = workspace_path("tmp", f"resume-video-{token}", create_dir=True)
    scene = module.VideoScene(1, "恢复测试", "测试", "旁白", "唯一提示词", 8)
    calls = {"submit": 0, "poll": 0}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.model = "test/video-model"

        def submit(self, prompt, duration, resolution, aspect_ratio):
            calls["submit"] += 1
            return {"id": "remote-job", "polling_url": "https://example.test/remote-job", "status": "submitted"}

        def poll(self, job, on_status=None):
            calls["poll"] += 1
            if calls["poll"] == 1:
                raise ConnectionError("temporary TLS interruption")
            if on_status:
                on_status("completed_remote")
            return b"clip"

    monkeypatch.setattr(module, "OpenRouterVideoClient", FakeClient)
    monkeypatch.setattr(module, "_write_validated_clip", lambda path, content: path.write_bytes(content))
    monkeypatch.setattr(module, "_concat_clips", lambda clips, output: output.write_bytes(b"final"))
    with pytest.raises(ConnectionError):
        module._execute_scenes([scene], output_dir, "full")
    output = module._execute_scenes([scene], output_dir, "full")
    assert calls == {"submit": 1, "poll": 2}
    assert output.exists()


def test_provider_failed_remote_job_is_not_reported_as_resumable():
    from app.video_generation import _output_directory

    workflow, _, task_id, _, _ = workflow_fixture()
    workflow.create_full_plan(task_id)
    _, document, _ = workflow.load_document(task_id)
    state_path = _output_directory(document) / "video_execution_full.json"
    state_path.write_text(json.dumps({
        "version": 1,
        "scenes": {
            "001-test": {"id": "failed-job", "status": "provider_failed"},
        },
    }), encoding="utf-8")

    recovery = workflow.video_recovery_info(task_id)
    assert recovery["resumable_remote_jobs"] == 0
    assert recovery["requires_new_submission"] is True
