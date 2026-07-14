import os
from datetime import datetime, timedelta, timezone

from app.cleanup import CleanupService
from app.db import Database


def cleanup_fixture(tmp_path):
    roots = {"research": tmp_path / "research", "videos": tmp_path / "videos"}
    for root in roots.values():
        root.mkdir()
    return CleanupService(
        Database(tmp_path / "app.db"), roots=roots, workspace_root=tmp_path
    ), roots


def make_version(root, key, content=b"data"):
    folder = root.joinpath(*key.split("/"))
    folder.mkdir(parents=True)
    (folder / "artifact.bin").write_bytes(content)
    return folder


def set_tree_time(path, value):
    timestamp = value.timestamp()
    for item in sorted(path.rglob("*"), reverse=True):
        os.utime(item, (timestamp, timestamp))
    os.utime(path, (timestamp, timestamp))


def test_cleanup_uses_latest_recursive_mtime_and_groups_research_with_video(tmp_path):
    service, roots = cleanup_fixture(tmp_path)
    now = datetime(2026, 7, 14, tzinfo=timezone.utc)
    old = now - timedelta(days=8)
    recent = now - timedelta(days=2)
    old_key = "2026-06-20/old-news/v001"
    kept_key = "2026-06-01/recently-generated/v001"
    for category in roots:
        folder = make_version(roots[category], old_key)
        set_tree_time(folder, old)
    folder = make_version(roots["research"], kept_key)
    set_tree_time(folder, recent)

    result = service.candidates(now=now)
    assert len(result["items"]) == 1
    item = result["items"][0]
    assert item["categories"] == ["research", "videos"]
    assert item["age_days"] == 8
    assert item["size_bytes"] == 8


def test_cleanup_deletes_only_selected_eligible_version(tmp_path, monkeypatch):
    service, roots = cleanup_fixture(tmp_path)
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=8)
    folders = []
    for key in ("2026-01-01/one/v001", "2026-01-02/two/v001"):
        folder = make_version(roots["research"], key)
        set_tree_time(folder, old)
        folders.append(folder)
    candidates = service.candidates(now=now)["items"]
    selected = next(item for item in candidates if item["title"] == "one")
    result = service.delete([selected["id"]])
    assert result["deleted_count"] == 1
    assert not folders[0].exists()
    assert folders[1].exists()


def test_cleanup_rejects_non_version_delete_target(tmp_path):
    service, roots = cleanup_fixture(tmp_path)
    try:
        service._validate_delete_target(roots["research"])
    except ValueError as exc:
        assert "拒绝删除" in str(exc)
    else:
        raise AssertionError("Cleanup root must never be accepted as a delete target")


def test_cleanup_never_lists_a_version_used_by_an_active_task(tmp_path):
    service, roots = cleanup_fixture(tmp_path)
    now = datetime(2026, 7, 14, tzinfo=timezone.utc)
    key = "2026-01-01/active-news/v001"
    folder = make_version(roots["research"], key)
    set_tree_time(folder, now - timedelta(days=30))

    task_id = "active-task"
    service.db.create(task_id, "2026-01-01", "Active news", "active-news")
    service.db.update(
        task_id,
        status="completed",
        stage="completed",
        progress=100,
        json_path=str((folder / "research.json").relative_to(tmp_path)),
        video_status="generating",
    )

    assert service.candidates(now=now)["items"] == []
