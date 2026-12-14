"""Atomic JSON database manager surviving GitHub Actions runner termination."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterator


class VideoStatus(str, Enum):
    PENDING = "PENDING"
    COLLECTED = "COLLECTED"
    DOWNLOADING = "DOWNLOADING"
    DOWNLOADED = "DOWNLOADED"
    UPLOADING = "UPLOADING"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"
    WAITING_FOR_QUOTA = "WAITING_FOR_QUOTA"
    SKIPPED = "SKIPPED"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def make_video_id(course_id: str, lesson_id: str, original_url: str) -> str:
    digest = hashlib.sha256(f"{course_id}|{lesson_id}|{original_url}".encode("utf-8")).hexdigest()
    return f"vid_{digest[:16]}"


class DatabaseManager:
    """Manages persistent JSON state under data/ with atomic writes and worker locks."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.videos_file = self.data_dir / "videos.json"
        self.batches_file = self.data_dir / "batches.json"
        self.queue_file = self.data_dir / "queue.json"
        self.quota_file = self.data_dir / "quota.json"
        self.system_file = self.data_dir / "system_state.json"
        self._ensure_initialized()

    def _default_videos(self) -> dict[str, Any]:
        return {"version": 1, "updated_at": utc_now_iso(), "videos": []}

    def _default_batches(self) -> dict[str, Any]:
        return {"version": 1, "updated_at": utc_now_iso(), "next_batch_number": 1, "batches": []}

    def _default_queue(self) -> dict[str, Any]:
        return {
            "version": 1,
            "updated_at": utc_now_iso(),
            "current_batch_number": None,
            "pending_video_ids": [],
            "active_locks": {},
        }

    def _default_quota(self) -> dict[str, Any]:
        return {
            "version": 1,
            "quota_window_pt_date": None,
            "units_used_today": 0,
            "configured_daily_limit": None,
            "requests_today": 0,
            "quota_exhausted": False,
            "exhausted_at": None,
            "reset_at": None,
            "last_quota_error": None,
            "updated_at": utc_now_iso(),
        }

    def _default_system(self) -> dict[str, Any]:
        return {
            "version": 1,
            "paused": False,
            "pause_reason": None,
            "last_workflow_execution": None,
            "last_workflow_name": None,
            "last_workflow_status": "idle",
            "last_error": None,
            "next_scheduled_execution": None,
            "recent_logs": [],
            "updated_at": utc_now_iso(),
        }

    def _ensure_initialized(self) -> None:
        defaults = {
            self.videos_file: self._default_videos,
            self.batches_file: self._default_batches,
            self.queue_file: self._default_queue,
            self.quota_file: self._default_quota,
            self.system_file: self._default_system,
        }
        for path, factory in defaults.items():
            if not path.exists():
                self._write_json(path, factory())

    def _read_json(self, path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_json(self, path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_name, path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    @contextmanager
    def _file_lock(self, name: str) -> Iterator[None]:
        lock_dir = self.data_dir / ".locks"
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock_path = lock_dir / f"{name}.lock"
        # Clean stale lock older than 10 minutes
        if lock_path.exists():
            age = datetime.now(timezone.utc).timestamp() - lock_path.stat().st_mtime
            if age > 600:
                lock_path.unlink(missing_ok=True)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, str(os.getpid()).encode("ascii"))
            yield
        finally:
            os.close(fd)
            lock_path.unlink(missing_ok=True)

    # --- Videos ---
    def load_videos(self) -> list[dict[str, Any]]:
        return list(self._read_json(self.videos_file).get("videos", []))

    def save_videos(self, videos: list[dict[str, Any]]) -> None:
        doc = {"version": 1, "updated_at": utc_now_iso(), "videos": videos}
        self._write_json(self.videos_file, doc)

    def get_video(self, video_id: str) -> dict[str, Any] | None:
        return next((v for v in self.load_videos() if v.get("video_id") == video_id), None)

    def find_video_by_url(self, original_url: str) -> dict[str, Any] | None:
        norm = original_url.strip()
        return next((v for v in self.load_videos() if v.get("original_url") == norm), None)

    def upsert_collected_video(self, entry: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Insert a new collected video idempotently; returns (record, created)."""
        with self._file_lock("videos"):
            videos = self.load_videos()
            existing = next(
                (
                    v
                    for v in videos
                    if v.get("original_url") == entry["original_url"]
                    or (entry.get("video_id") and v.get("video_id") == entry["video_id"])
                ),
                None,
            )
            if existing is not None:
                return existing, False

            now = utc_now_iso()
            video_id = entry.get("video_id") or make_video_id(
                str(entry["course_id"]),
                str(entry["lesson_id"]),
                str(entry["original_url"]),
            )
            record = {
                "video_id": video_id,
                "course_id": entry["course_id"],
                "course_title": entry["course_title"],
                "subject_id": entry.get("subject_id", "general"),
                "subject_name": entry.get("subject_name", "General"),
                "chapter_id": entry.get("chapter_id", "general"),
                "chapter_title": entry.get("chapter_title", entry["course_title"]),
                "lesson_id": entry["lesson_id"],
                "lesson_title": entry["lesson_title"],
                "lesson_order": int(entry.get("lesson_order", len(videos) + 1)),
                "original_url": entry["original_url"],
                "youtube_id": None,
                "youtube_url": None,
                "batch_number": None,
                "processing_status": VideoStatus.COLLECTED.value,
                "download_status": VideoStatus.PENDING.value,
                "upload_status": VideoStatus.PENDING.value,
                "retry_count": 0,
                "next_retry_at": None,
                "last_error": None,
                "created_at": now,
                "updated_at": now,
                "published_at": None,
                "website_published": False,
                "worker_lock_id": None,
                "lock_expires_at": None,
            }
            videos.append(record)
            self.save_videos(videos)
            return record, True

    def update_video(self, video_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        with self._file_lock("videos"):
            videos = self.load_videos()
            for idx, video in enumerate(videos):
                if video.get("video_id") == video_id:
                    merged = {**video, **updates, "updated_at": utc_now_iso()}
                    videos[idx] = merged
                    self.save_videos(videos)
                    return merged
        raise KeyError(f"Unknown video_id: {video_id}")

    def claim_video(self, video_id: str, worker_id: str, ttl_seconds: int = 1800) -> bool:
        """Atomically claim a video so two concurrent workers cannot process it simultaneously."""
        with self._file_lock("videos"):
            videos = self.load_videos()
            now_dt = datetime.now(timezone.utc)
            for idx, video in enumerate(videos):
                if video.get("video_id") != video_id:
                    continue
                if video.get("processing_status") in (VideoStatus.PUBLISHED.value, VideoStatus.SKIPPED.value):
                    return False
                existing_lock = video.get("worker_lock_id")
                expires_raw = video.get("lock_expires_at")
                if existing_lock and existing_lock != worker_id and expires_raw:
                    try:
                        expires_dt = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
                        if expires_dt > now_dt:
                            return False
                    except ValueError:
                        pass
                video["worker_lock_id"] = worker_id
                video["lock_expires_at"] = (now_dt + timedelta(seconds=ttl_seconds)).isoformat().replace("+00:00", "Z")
                video["updated_at"] = utc_now_iso()
                videos[idx] = video
                self.save_videos(videos)
                return True
        return False

    def release_video_lock(self, video_id: str, worker_id: str) -> None:
        with self._file_lock("videos"):
            videos = self.load_videos()
            for idx, video in enumerate(videos):
                if video.get("video_id") == video_id and video.get("worker_lock_id") in (None, worker_id):
                    video["worker_lock_id"] = None
                    video["lock_expires_at"] = None
                    video["updated_at"] = utc_now_iso()
                    videos[idx] = video
                    self.save_videos(videos)
                    return

    # --- Batches ---
    def load_batches_doc(self) -> dict[str, Any]:
        return self._read_json(self.batches_file)

    def save_batches_doc(self, doc: dict[str, Any]) -> None:
        doc["updated_at"] = utc_now_iso()
        self._write_json(self.batches_file, doc)

    # --- Queue ---
    def load_queue(self) -> dict[str, Any]:
        return self._read_json(self.queue_file)

    def save_queue(self, doc: dict[str, Any]) -> None:
        doc["updated_at"] = utc_now_iso()
        self._write_json(self.queue_file, doc)

    # --- Quota ---
    def load_quota(self) -> dict[str, Any]:
        return self._read_json(self.quota_file)

    def save_quota(self, doc: dict[str, Any]) -> None:
        doc["updated_at"] = utc_now_iso()
        self._write_json(self.quota_file, doc)

    # --- System State ---
    def load_system_state(self) -> dict[str, Any]:
        return self._read_json(self.system_file)

    def save_system_state(self, doc: dict[str, Any]) -> None:
        doc["updated_at"] = utc_now_iso()
        self._write_json(self.system_file, doc)

    def record_event(
        self,
        workflow_name: str,
        status: str,
        message: str,
        error: str | None = None,
    ) -> dict[str, Any]:
        state = self.load_system_state()
        now = utc_now_iso()
        state["last_workflow_execution"] = now
        state["last_workflow_name"] = workflow_name
        state["last_workflow_status"] = status
        if error is not None:
            state["last_error"] = error
        elif status == "completed":
            state["last_error"] = None
        logs = list(state.get("recent_logs", []))
        logs.insert(
            0,
            {
                "timestamp": now,
                "workflow": workflow_name,
                "status": status,
                "message": message,
                "error": error,
            },
        )
        state["recent_logs"] = logs[:100]
        self.save_system_state(state)
        return state
