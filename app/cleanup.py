from __future__ import annotations

import hashlib
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.db import Database
from app.paths import ROOT, workspace_path


RETENTION_DAYS = 7
VERSION_PATTERN = re.compile(r"^v\d{3,}$")


class CleanupService:
    """Discover and explicitly delete stale generated task versions."""

    def __init__(
        self, db: Database, retention_days: int = RETENTION_DAYS,
        roots: dict[str, Path] | None = None, workspace_root: Path = ROOT,
    ):
        self.db = db
        self.retention_days = retention_days
        self.workspace_root = workspace_root.resolve()
        self.roots = roots or {
            "research": workspace_path("data", "research", create_dir=True),
            "videos": workspace_path("data", "videos", create_dir=True),
        }

    def candidates(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        cutoff = now - timedelta(days=self.retention_days)
        groups: dict[str, dict[str, Any]] = {}
        for category, base in self.roots.items():
            for path in base.glob("*/*/v*"):
                if not path.is_dir() or not VERSION_PATTERN.fullmatch(path.name):
                    continue
                relative = path.relative_to(base)
                if len(relative.parts) != 3:
                    continue
                key = "/".join(relative.parts)
                group = groups.setdefault(key, {"paths": {}, "key": key})
                group["paths"][category] = path

        tasks = self.db.all_tasks()
        task_by_directory: dict[str, dict[str, Any]] = {}
        for task in tasks:
            for field in ("json_path", "markdown_path", "video_plan_path", "video_path"):
                value = task.get(field)
                if value:
                    task_by_directory[str(Path(value).parent).casefold()] = task

        items: list[dict[str, Any]] = []
        for key, group in groups.items():
            paths: list[Path] = list(group["paths"].values())
            last_updated = max(self._latest_mtime(path) for path in paths)
            if last_updated >= cutoff:
                continue
            task = None
            for path in paths:
                task = task_by_directory.get(str(path.relative_to(self.workspace_root)).casefold())
                if task:
                    break
            if task and (
                task.get("status") in {"queued", "running"}
                or task.get("video_status") in {"preparing", "generating"}
            ):
                # An old version can be resumed after days of inactivity. Never
                # offer its files for deletion while a worker may still use them.
                continue
            date_name, title_slug, version_name = key.split("/", 2)
            candidate_id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
            items.append({
                "id": candidate_id,
                "task_id": task.get("id") if task else None,
                "requested_date": task.get("requested_date") if task else date_name,
                "title": task.get("requested_title") if task else title_slug,
                "version": task.get("version") if task else int(version_name[1:]),
                "last_updated": last_updated.isoformat(),
                "age_days": max(0, (now - last_updated).days),
                "size_bytes": sum(self._directory_size(path) for path in paths),
                "categories": sorted(group["paths"]),
                "paths": [str(path.relative_to(self.workspace_root)) for path in paths],
            })
        items.sort(key=lambda item: item["last_updated"])
        return {
            "retention_days": self.retention_days,
            "cutoff": cutoff.isoformat(),
            "items": items,
            "total_size_bytes": sum(item["size_bytes"] for item in items),
        }

    def delete(self, candidate_ids: list[str]) -> dict[str, Any]:
        current = self.candidates()
        available = {item["id"]: item for item in current["items"]}
        unknown = sorted(set(candidate_ids) - set(available))
        if unknown:
            raise ValueError("部分清理项已变化或不再满足 7 天条件，请刷新清理列表后重试。")

        deleted: list[dict[str, Any]] = []
        task_ids: set[str] = set()
        for candidate_id in dict.fromkeys(candidate_ids):
            item = available[candidate_id]
            for relative_value in item["paths"]:
                path = (self.workspace_root / relative_value).resolve()
                self._validate_delete_target(path)
                if path.exists():
                    shutil.rmtree(path)
                self._remove_empty_parents(path.parent)
            if item.get("task_id"):
                task_ids.add(item["task_id"])
            deleted.append(item)
        if task_ids:
            self.db.mark_cleaned(task_ids)
        return {
            "deleted": deleted,
            "deleted_count": len(deleted),
            "freed_bytes": sum(item["size_bytes"] for item in deleted),
        }

    def _validate_delete_target(self, path: Path) -> None:
        resolved = path.resolve()
        valid = False
        for base in self.roots.values():
            base_resolved = base.resolve()
            try:
                relative = resolved.relative_to(base_resolved)
            except ValueError:
                continue
            valid = len(relative.parts) == 3 and bool(VERSION_PATTERN.fullmatch(relative.parts[-1]))
            if valid:
                break
        if not valid:
            raise ValueError(f"拒绝删除不符合版本目录结构的路径：{path}")

    def _remove_empty_parents(self, path: Path) -> None:
        allowed_roots = {base.resolve() for base in self.roots.values()}
        current = path.resolve()
        while current not in allowed_roots:
            if not current.exists() or any(current.iterdir()):
                break
            current.rmdir()
            current = current.parent

    @staticmethod
    def _latest_mtime(path: Path) -> datetime:
        timestamps = [path.stat().st_mtime]
        timestamps.extend(item.stat().st_mtime for item in path.rglob("*") if item.exists())
        return datetime.fromtimestamp(max(timestamps), tz=timezone.utc)

    @staticmethod
    def _directory_size(path: Path) -> int:
        return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())
