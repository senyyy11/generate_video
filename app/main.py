from __future__ import annotations

import logging
import uuid

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.db import Database
from app.matching import normalize_title
from app.models import ResearchRequest, TaskView
from app.paths import ROOT, configure_process_environment, inside_root, workspace_path
from app.runner import TaskRunner

configure_process_environment()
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
    }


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


@app.get("/api/research/{task_id}", response_model=TaskView)
def get_research(task_id: str) -> TaskView:
    task = db.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在。")
    return _view(task)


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
        id=task["id"], status=task["status"], stage=task["stage"], progress=task["progress"],
        error=task.get("error"), summary=task.get("summary"), markdown_path=task.get("markdown_path"),
        json_path=task.get("json_path"), candidates=task.get("candidates", []), reused=reused,
    )
