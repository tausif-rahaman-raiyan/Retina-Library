"""Queue state machine, retry backoff, pause/resume, and worker coordination."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..database import DatabaseManager, VideoStatus
from ..database.database import utc_now_iso
from ..logger import get_logger

logger = get_logger(__name__)


class QueueManager:
    """Coordinates pending, retrying, quota-paused, and active queue entries."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        max_retries: int = 3,
        backoff_base_seconds: int = 300,
    ) -> None:
        self.db = db
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds

    def is_paused(self) -> bool:
        return bool(self.db.load_system_state().get("paused", False))

    def pause(self, reason: str) -> dict[str, Any]:
        state = self.db.load_system_state()
        state["paused"] = True
        state["pause_reason"] = reason
        self.db.save_system_state(state)
        return self.db.record_event("queue", "paused", reason)

    def resume(self) -> dict[str, Any]:
        state = self.db.load_system_state()
        state["paused"] = False
        state["pause_reason"] = None
        self.db.save_system_state(state)
        return self.db.record_event("queue", "resumed", "Automation resumed.")

    def sync_pending_queue(self, batch_number: int | None = None) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        videos = self.db.load_videos()
        eligible: list[dict[str, Any]] = []

        for video in videos:
            if batch_number is not None and video.get("batch_number") != batch_number:
                continue
            status = video.get("processing_status")
            if status in (VideoStatus.PENDING.value, VideoStatus.DOWNLOADED.value, VideoStatus.WAITING_FOR_QUOTA.value):
                eligible.append(video)
            elif status == VideoStatus.FAILED.value and int(video.get("retry_count", 0)) < self.max_retries:
                next_retry_raw = video.get("next_retry_at")
                if not next_retry_raw:
                    eligible.append(video)
                else:
                    try:
                        retry_dt = datetime.fromisoformat(next_retry_raw.replace("Z", "+00:00"))
                        if retry_dt <= now:
                            eligible.append(video)
                    except ValueError:
                        eligible.append(video)

        eligible.sort(key=lambda v: (int(v.get("batch_number") or 0), int(v.get("lesson_order") or 0)))

        queue_doc = self.db.load_queue()
        queue_doc["current_batch_number"] = batch_number if batch_number is not None else queue_doc.get("current_batch_number")
        queue_doc["pending_video_ids"] = [v["video_id"] for v in eligible]
        self.db.save_queue(queue_doc)
        return eligible

    def record_failure(self, video_id: str, error_message: str, *, stage: str = "processing") -> dict[str, Any]:
        video = self.db.get_video(video_id)
        if not video:
            raise KeyError(f"Unknown video_id: {video_id}")
        retries = int(video.get("retry_count", 0)) + 1
        delay = self.backoff_base_seconds * (2 ** max(0, retries - 1))
        next_retry = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat().replace("+00:00", "Z")

        updates: dict[str, Any] = {
            "processing_status": VideoStatus.FAILED.value,
            "retry_count": retries,
            "next_retry_at": next_retry if retries < self.max_retries else None,
            "last_error": f"[{stage}] {error_message}",
        }
        if stage == "download":
            updates["download_status"] = VideoStatus.FAILED.value
        elif stage == "upload":
            updates["upload_status"] = VideoStatus.FAILED.value

        logger.warning("Video %s failed (%s, retry %d/%d): %s", video_id, stage, retries, self.max_retries, error_message)
        return self.db.update_video(video_id, updates)

    def mark_waiting_for_quota(self, video_ids: list[str], reason: str) -> None:
        for vid in video_ids:
            video = self.db.get_video(vid)
            if not video or video.get("processing_status") == VideoStatus.PUBLISHED.value:
                continue
            self.db.update_video(
                vid,
                {
                    "processing_status": VideoStatus.WAITING_FOR_QUOTA.value,
                    "upload_status": VideoStatus.WAITING_FOR_QUOTA.value,
                    "last_error": reason,
                },
            )

    def requeue_quota_waiting(self) -> int:
        count = 0
        for video in self.db.load_videos():
            if video.get("processing_status") == VideoStatus.WAITING_FOR_QUOTA.value:
                self.db.update_video(
                    video["video_id"],
                    {
                        "processing_status": VideoStatus.PENDING.value,
                        "upload_status": VideoStatus.PENDING.value,
                        "last_error": None,
                    },
                )
                count += 1
        return count

    def retry_failed_videos(self, *, force: bool = False) -> int:
        now = datetime.now(timezone.utc)
        requeued = 0
        for video in self.db.load_videos():
            if video.get("processing_status") != VideoStatus.FAILED.value:
                continue
            retries = int(video.get("retry_count", 0))
            if not force and retries >= self.max_retries:
                continue
            next_retry_raw = video.get("next_retry_at")
            if not force and next_retry_raw:
                try:
                    if datetime.fromisoformat(next_retry_raw.replace("Z", "+00:00")) > now:
                        continue
                except ValueError:
                    pass
            updates: dict[str, Any] = {
                "processing_status": VideoStatus.PENDING.value,
                "next_retry_at": None,
                "last_error": None,
            }
            if force and retries >= self.max_retries:
                updates["retry_count"] = max(0, self.max_retries - 1)
            self.db.update_video(video["video_id"], updates)
            requeued += 1
        if requeued:
            self.db.record_event("retry_failed", "completed", f"Requeued {requeued} failed video(s).")
        return requeued
