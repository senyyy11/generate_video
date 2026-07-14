from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from app.db import Database
from app.models import EditableScene
from app.paths import ROOT, inside_root
from app.research_service import ResearchService
from app.video_generation import (
    HARD_MAX_VIDEO_SECONDS,
    MAX_CONCISE_VIDEO_SCENES,
    MAX_FULL_VIDEO_SCENES,
    MIN_VIDEO_SCENES,
    MIN_VIDEO_SECONDS,
    VideoScene,
    _output_directory,
    build_scenes,
    build_scenes_from_script,
    execute_saved_plan,
    load_or_create_concise_script,
    write_plan,
)

logger = logging.getLogger("alphasignal.workflow")


class WorkflowService:
    """Persist and execute the user-reviewed research-to-video workflow."""

    def __init__(self, db: Database):
        self.db = db
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="video-workflow")
        self._active_video_tasks: set[str] = set()
        self._active_lock = threading.Lock()

    def load_document(self, task_id: str) -> tuple[dict[str, Any], dict[str, Any], Path]:
        task = self._completed_task(task_id)
        if not task.get("json_path"):
            raise LookupError("研究 JSON 尚未生成。")
        path = inside_root(ROOT / task["json_path"])
        if not path.exists():
            raise FileNotFoundError("研究 JSON 已被移除。")
        document = json.loads(path.read_text(encoding="utf-8"))
        if task.get("markdown_path"):
            markdown_path = inside_root(ROOT / task["markdown_path"])
            if markdown_path.exists():
                document["research_markdown"] = markdown_path.read_text(encoding="utf-8")
        markdown = document.get("research_markdown", "")
        if markdown:
            content, warnings = ResearchService.parse_markdown(markdown)
            document["research"] = content.model_dump(mode="json")
            document["research_parse_warnings"] = warnings
        return task, document, path

    def save_research(self, task_id: str, markdown: str) -> dict[str, Any]:
        task, document, json_path = self.load_document(task_id)
        markdown = markdown.strip() + "\n"
        content, warnings = ResearchService.parse_markdown(markdown)
        document["research_markdown"] = markdown
        document["research_parse_warnings"] = warnings
        document["research"] = content.model_dump(mode="json")
        if not task.get("markdown_path"):
            raise LookupError("研究 Markdown 路径缺失。")
        markdown_path = inside_root(ROOT / task["markdown_path"])
        self._atomic_text(markdown_path, markdown)
        self._atomic_json(json_path, document)
        self.db.update(
            task_id,
            summary=content.one_sentence_summary,
            workflow_stage="research_edited",
            video_status="not_started",
            video_progress=0,
            video_error=None,
            video_plan_path=None,
            video_script_mode=None,
            video_path=None,
        )
        return document

    def create_full_plan(self, task_id: str) -> dict[str, Any]:
        _, document, _ = self.load_document(task_id)
        output_dir = _output_directory(document)
        path = write_plan(
            document,
            build_scenes(document),
            output_dir,
            script_mode="full",
            filename="generation_plan_full.json",
        )
        self.db.update(
            task_id,
            workflow_stage="full_plan_ready",
            video_status="ready",
            video_progress=0,
            video_error=None,
            video_plan_path=str(path.relative_to(ROOT)),
            video_script_mode="full",
            video_path=None,
        )
        return self._read_json(path)

    def get_plan(self, task_id: str, mode: str) -> dict[str, Any]:
        path = self._plan_path(task_id, mode)
        if not path.exists():
            raise FileNotFoundError(f"{mode} 视频场景计划尚未生成。")
        return self._read_json(path)

    def save_plan(self, task_id: str, mode: str, scenes: list[EditableScene]) -> dict[str, Any]:
        task = self._completed_task(task_id)
        if task.get("video_status") == "generating":
            raise RuntimeError("视频正在生成，暂时不能修改场景计划。")
        path = self._plan_path(task_id, mode)
        if not path.exists():
            raise FileNotFoundError(f"{mode} 视频场景计划尚未生成。")
        maximum = MAX_CONCISE_VIDEO_SCENES if mode == "concise" else MAX_FULL_VIDEO_SCENES
        if not MIN_VIDEO_SCENES <= len(scenes) <= maximum:
            raise ValueError(f"{mode} 视频脚本必须包含 {MIN_VIDEO_SCENES}–{maximum} 个场景。")
        total_duration = sum(scene.duration for scene in scenes)
        if not MIN_VIDEO_SECONDS <= total_duration <= HARD_MAX_VIDEO_SECONDS:
            raise ValueError(
                f"视频总时长为 {total_duration} 秒，必须在 {MIN_VIDEO_SECONDS}–{HARD_MAX_VIDEO_SECONDS} 秒之间。"
            )
        plan = self._read_json(path)
        plan["scenes"] = [
            {
                "index": index,
                "name": scene.name.strip(),
                "purpose": scene.purpose.strip(),
                "narration": scene.narration.strip(),
                "prompt": scene.prompt.strip(),
                "duration": scene.duration,
            }
            for index, scene in enumerate(scenes, 1)
        ]
        plan.setdefault("video", {})["total_duration_seconds"] = total_duration
        self._atomic_json(path, plan)
        self.db.update(
            task_id,
            workflow_stage=f"{mode}_plan_ready",
            video_status="ready",
            video_progress=0,
            video_error=None,
            video_plan_path=str(path.relative_to(ROOT)),
            video_script_mode=mode,
            video_path=None,
        )
        return plan

    def submit_concise(self, task_id: str) -> None:
        task = self._completed_task(task_id)
        if task.get("video_status") in {"preparing", "generating"}:
            raise RuntimeError("已有视频工作正在进行，请等待完成。")
        self.get_plan(task_id, "full")
        self.db.update(
            task_id,
            workflow_stage="concising",
            video_status="preparing",
            video_progress=5,
            video_error=None,
            video_script_mode="concise",
            video_path=None,
        )
        self.pool.submit(self._run_concise, task_id)

    def submit_video(self, task_id: str, mode: str) -> None:
        task = self._completed_task(task_id)
        if task.get("video_status") in {"preparing", "generating"}:
            raise RuntimeError("已有视频工作正在进行，请等待完成。")
        path = self._plan_path(task_id, mode)
        if not path.exists():
            raise FileNotFoundError(f"{mode} 视频场景计划尚未生成。")
        self._start_video_worker(task_id, path, mode)

    def resume_video(self, task_id: str) -> None:
        task = self._completed_task(task_id)
        mode = str(task.get("video_script_mode") or "full")
        path = self._plan_path(task_id, mode)
        if not path.exists():
            raise FileNotFoundError(f"{mode} 视频场景计划尚未生成。")
        self._start_video_worker(task_id, path, mode)

    def video_recovery_info(self, task_id: str) -> dict[str, Any]:
        task, document, _ = self.load_document(task_id)
        mode = str(task.get("video_script_mode") or "full")
        state_path = inside_root(_output_directory(document) / f"video_execution_{mode}.json")
        state: dict[str, Any] = {}
        if state_path.exists():
            try:
                state = self._read_json(state_path)
            except (ValueError, OSError):
                state = {}
        entries = list((state.get("scenes") or {}).values())
        resumable = [
            entry for entry in entries
            if entry.get("id") and entry.get("status") not in {"completed", "provider_failed"}
        ]
        return {
            "mode": mode,
            "has_execution_state": state_path.exists(),
            "resumable_remote_jobs": len(resumable),
            "completed_scenes": sum(entry.get("status") == "completed" for entry in entries),
            "requires_new_submission": not bool(resumable),
        }

    def _start_video_worker(self, task_id: str, path: Path, mode: str) -> None:
        with self._active_lock:
            if task_id in self._active_video_tasks:
                raise RuntimeError("该视频任务已在当前服务中运行，无需重复启动。")
            self._active_video_tasks.add(task_id)
        try:
            self.db.update(
                task_id,
                workflow_stage="video_generating",
                video_status="generating",
                video_progress=1,
                video_error=None,
                video_plan_path=str(path.relative_to(ROOT)),
                video_script_mode=mode,
                video_path=None,
            )
            self.pool.submit(self._run_video, task_id, path)
        except Exception:
            with self._active_lock:
                self._active_video_tasks.discard(task_id)
            raise

    def _run_concise(self, task_id: str) -> None:
        try:
            _, document, _ = self.load_document(task_id)
            full_plan = self.get_plan(task_id, "full")
            output_dir = _output_directory(document)
            script, script_path = load_or_create_concise_script(
                document, output_dir, source_scenes=full_plan["scenes"]
            )
            scenes = build_scenes_from_script(document, script)
            path = write_plan(
                document,
                scenes,
                output_dir,
                script_mode="concise",
                script_path=script_path,
                filename="generation_plan_concise.json",
            )
            self.db.update(
                task_id,
                workflow_stage="concise_plan_ready",
                video_status="ready",
                video_progress=100,
                video_error=None,
                video_plan_path=str(path.relative_to(ROOT)),
                video_script_mode="concise",
            )
        except Exception as exc:
            logger.exception("Concise script task %s failed", task_id)
            self.db.update(
                task_id,
                workflow_stage="concise_failed",
                video_status="failed",
                video_progress=100,
                video_error=str(exc)[:1000],
            )

    def _run_video(self, task_id: str, plan_path: Path) -> None:
        try:
            def progress(done: int, total: int) -> None:
                self.db.update(task_id, video_progress=min(95, max(2, round(done / total * 90))))

            video_path = execute_saved_plan(plan_path, progress_callback=progress)
            self.db.update(
                task_id,
                workflow_stage="video_completed",
                video_status="completed",
                video_progress=100,
                video_error=None,
                video_path=str(video_path.relative_to(ROOT)),
            )
        except Exception as exc:
            logger.exception("Video generation task %s failed", task_id)
            self.db.update(
                task_id,
                workflow_stage="video_failed",
                video_status="failed",
                video_progress=100,
                video_error=str(exc)[:1000],
            )
        finally:
            with self._active_lock:
                self._active_video_tasks.discard(task_id)

    def _plan_path(self, task_id: str, mode: str) -> Path:
        if mode not in {"full", "concise"}:
            raise ValueError("视频脚本模式只能是 full 或 concise。")
        _, document, _ = self.load_document(task_id)
        return inside_root(_output_directory(document) / f"generation_plan_{mode}.json")

    def _completed_task(self, task_id: str) -> dict[str, Any]:
        task = self.db.get(task_id)
        if not task:
            raise LookupError("任务不存在。")
        if task.get("status") != "completed":
            raise RuntimeError("研究任务尚未完成。")
        return task

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _atomic_json(path: Path, value: dict[str, Any]) -> None:
        temporary = path.with_suffix(path.suffix + ".part")
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _atomic_text(path: Path, value: str) -> None:
        temporary = path.with_suffix(path.suffix + ".part")
        try:
            temporary.write_text(value, encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
