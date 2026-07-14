from __future__ import annotations

import logging
import os
import uuid

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv

from app.config import get_settings
from app.cleanup import CleanupService
from app.db import Database
from app.matching import normalize_title
from app.models import CleanupRequest, ResearchMarkdownUpdate, ResearchRequest, ScenePlanUpdate, TaskView, VideoGenerationRequest
from app.paths import ROOT, configure_process_environment, inside_root, workspace_path
from app.runner import TaskRunner
from app.workflow import WorkflowService

configure_process_environment()
load_dotenv(workspace_path("secrets", ".env"), encoding="utf-8")
workspace_path("logs", create_dir=True)
logging.basicConfig(
    filename=workspace_path("logs", "app.log"),
    encoding="utf-8",
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

settings = get_settings()
db = Database(inside_root(settings.database_path))
runner = TaskRunner(db, settings)
workflow = WorkflowService(db)
cleanup = CleanupService(db)
app = FastAPI(title="AlphaSignal 新闻研究", version="0.1.0")
app.mount("/static", StaticFiles(directory=workspace_path("app", "static")), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(workspace_path("app", "static", "index.html"))


@app.get("/api/health")
def health() -> dict[str, object]:
    return {
        "ok": True,
        "qq_mail_configured": bool(settings.qq_mail_address and settings.qq_mail_app_password),
        "gmail_configured": bool(settings.gmail_address and settings.gmail_app_password),
        "openrouter_configured": bool(settings.openrouter_api_key),
        "research_model": settings.openrouter_model,
        "video_configured": bool(os.getenv("VIDEO_API_KEY") and os.getenv("VIDEO_MODEL")),
        "video_model": os.getenv("VIDEO_MODEL", ""),
    }


@app.get("/api/cleanup/candidates")
def cleanup_candidates() -> dict:
    return cleanup.candidates()


@app.post("/api/cleanup/delete")
def cleanup_delete(request: CleanupRequest) -> dict:
    try:
        return cleanup.delete(request.candidate_ids)
    except Exception as exc:
        raise _workflow_http_error(exc) from exc


@app.post("/api/research", response_model=TaskView, status_code=202)
def create_research(request: ResearchRequest) -> TaskView:
    normalized = normalize_title(request.title)
    if not request.force_refresh:
        existing = db.reusable(request.date.isoformat(), normalized)
        if existing:
            return _view(existing, reused=True)
    task_id = str(uuid.uuid4())
    db.create(task_id, request.date.isoformat(), request.title.strip(), normalized)
    runner.submit(task_id)
    return _view(db.get(task_id))


@app.get("/api/research/recent", response_model=list[TaskView])
def recent_research(limit: int = 20) -> list[TaskView]:
    return [_view(task) for task in db.recent(limit)]


@app.get("/api/research/{task_id}", response_model=TaskView)
def get_research(task_id: str) -> TaskView:
    task = db.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在。")
    return _view(task)


@app.get("/api/research/{task_id}/document")
def get_research_document(task_id: str) -> dict:
    try:
        _, document, _ = workflow.load_document(task_id)
        return document
    except Exception as exc:
        raise _workflow_http_error(exc) from exc


@app.put("/api/research/{task_id}/document")
def update_research_document(task_id: str, update: ResearchMarkdownUpdate) -> dict:
    try:
        return workflow.save_research(task_id, update.markdown)
    except Exception as exc:
        raise _workflow_http_error(exc) from exc


@app.post("/api/research/{task_id}/video/plan")
def create_video_plan(task_id: str) -> dict:
    try:
        return workflow.create_full_plan(task_id)
    except Exception as exc:
        raise _workflow_http_error(exc) from exc


@app.get("/api/research/{task_id}/video/plan/{mode}")
def get_video_plan(task_id: str, mode: str) -> dict:
    try:
        return workflow.get_plan(task_id, mode)
    except Exception as exc:
        raise _workflow_http_error(exc) from exc


@app.put("/api/research/{task_id}/video/plan/{mode}")
def update_video_plan(task_id: str, mode: str, update: ScenePlanUpdate) -> dict:
    try:
        return workflow.save_plan(task_id, mode, update.scenes)
    except Exception as exc:
        raise _workflow_http_error(exc) from exc


@app.post("/api/research/{task_id}/video/concise", response_model=TaskView, status_code=202)
def create_concise_video_plan(task_id: str) -> TaskView:
    try:
        workflow.submit_concise(task_id)
        return _view(db.get(task_id))
    except Exception as exc:
        raise _workflow_http_error(exc) from exc


@app.post("/api/research/{task_id}/video/generate", response_model=TaskView, status_code=202)
def generate_video(task_id: str, request: VideoGenerationRequest) -> TaskView:
    try:
        workflow.submit_video(task_id, request.mode)
        return _view(db.get(task_id))
    except Exception as exc:
        raise _workflow_http_error(exc) from exc


@app.post("/api/research/{task_id}/video/resume", response_model=TaskView, status_code=202)
def resume_video(task_id: str) -> TaskView:
    try:
        workflow.resume_video(task_id)
        return _view(db.get(task_id))
    except Exception as exc:
        raise _workflow_http_error(exc) from exc


@app.get("/api/research/{task_id}/video/recovery")
def video_recovery(task_id: str) -> dict:
    try:
        return workflow.video_recovery_info(task_id)
    except Exception as exc:
        raise _workflow_http_error(exc) from exc


@app.get("/api/research/{task_id}/video/file")
def get_video_file(task_id: str) -> FileResponse:
    task = db.get(task_id)
    if not task or not task.get("video_path"):
        raise HTTPException(status_code=404, detail="最终视频尚未生成。")
    path = inside_root(ROOT / task["video_path"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="最终视频已被移除。")
    return FileResponse(path, filename=path.name, media_type="video/mp4")


@app.get("/api/research/{task_id}/file/{kind}")
def get_result_file(task_id: str, kind: str) -> FileResponse:
    if kind not in {"markdown", "json"}:
        raise HTTPException(status_code=404, detail="文件类型不存在。")
    task = db.get(task_id)
    key = "markdown_path" if kind == "markdown" else "json_path"
    if not task or not task.get(key):
        raise HTTPException(status_code=404, detail="结果文件不存在。")
    path = inside_root(ROOT / task[key])
    if not path.exists():
        raise HTTPException(status_code=404, detail="结果文件已被移除。")
    return FileResponse(path, filename=path.name)


def _view(task: dict | None, reused: bool = False) -> TaskView:
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在。")
    return TaskView(
        id=task["id"], requested_date=task.get("requested_date", ""),
        requested_title=task.get("requested_title", ""), version=task.get("version", 1),
        status=task["status"], stage=task["stage"], progress=task["progress"],
        error=task.get("error"), summary=task.get("summary"), markdown_path=task.get("markdown_path"),
        json_path=task.get("json_path"), candidates=task.get("candidates", []), reused=reused,
        workflow_stage=task.get("workflow_stage", "research"),
        video_status=task.get("video_status", "not_started"),
        video_progress=task.get("video_progress", 0),
        video_error=task.get("video_error"),
        video_plan_path=task.get("video_plan_path"),
        video_script_mode=task.get("video_script_mode"),
        video_path=task.get("video_path"),
        updated_at=task.get("updated_at", ""),
    )


def _workflow_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (LookupError, FileNotFoundError)):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, RuntimeError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=422, detail=str(exc))
    logging.getLogger("alphasignal").exception("Workflow API failed")
    return HTTPException(status_code=500, detail="工作流执行失败，请查看本地日志。")
