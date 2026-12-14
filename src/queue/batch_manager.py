"""Batch Manager strictly grouping up to 9 eligible videos per batch in lesson order."""

from __future__ import annotations

from typing import Any

from ..database import DatabaseManager, VideoStatus
from ..database.database import utc_now_iso
from ..logger import get_logger

logger = get_logger(__name__)


class BatchManager:
    """Partitions collected eligible videos into batches of exactly 9 (or partial final batch)."""

    def __init__(self, db: DatabaseManager, batch_size: int = 9) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self.db = db
        self.batch_size = batch_size

    def get_active_batch(self) -> dict[str, Any] | None:
        doc = self.db.load_batches_doc()
        for batch in doc.get("batches", []):
            if batch.get("status") in ("QUEUED", "PROCESSING", "WAITING_FOR_QUOTA"):
                return batch
        return None

    def create_next_batch(self) -> dict[str, Any] | None:
        """Create the next batch of up to 9 eligible unbatched videos, or return existing active batch."""
        active = self.get_active_batch()
        if active is not None:
            return active

        videos = self.db.load_videos()
        eligible = [
            v
            for v in videos
            if v.get("batch_number") is None
            and v.get("processing_status") in (VideoStatus.COLLECTED.value, VideoStatus.PENDING.value)
        ]
        eligible.sort(key=lambda v: (str(v.get("course_id", "")), int(v.get("lesson_order", 0)), str(v.get("created_at", ""))))

        if not eligible:
            return None

        selected = eligible[: self.batch_size]
        doc = self.db.load_batches_doc()
        batch_num = int(doc.get("next_batch_number") or 1)
        now = utc_now_iso()

        video_ids = [v["video_id"] for v in selected]
        for vid in video_ids:
            self.db.update_video(
                vid,
                {
                    "batch_number": batch_num,
                    "processing_status": VideoStatus.PENDING.value,
                },
            )

        batch_record = {
            "batch_number": batch_num,
            "video_ids": video_ids,
            "total_videos": len(video_ids),
            "published_count": 0,
            "failed_count": 0,
            "waiting_quota_count": 0,
            "status": "QUEUED",
            "is_partial_final_batch": len(video_ids) < self.batch_size,
            "created_at": now,
            "last_execution_at": None,
            "completed_at": None,
        }
        doc.setdefault("batches", []).append(batch_record)
        doc["next_batch_number"] = batch_num + 1
        self.db.save_batches_doc(doc)

        queue_doc = self.db.load_queue()
        queue_doc["current_batch_number"] = batch_num
        queue_doc["pending_video_ids"] = video_ids
        self.db.save_queue(queue_doc)

        logger.info("Created Batch %03d with %d video(s).", batch_num, len(video_ids))
        return batch_record

    def refresh_batch_progress(self, batch_number: int) -> dict[str, Any] | None:
        doc = self.db.load_batches_doc()
        videos_by_id = {v["video_id"]: v for v in self.db.load_videos()}
        updated_batch: dict[str, Any] | None = None

        for idx, batch in enumerate(doc.get("batches", [])):
            if int(batch.get("batch_number", -1)) != int(batch_number):
                continue

            vids = [videos_by_id[vid] for vid in batch.get("video_ids", []) if vid in videos_by_id]
            published = sum(1 for v in vids if v.get("processing_status") == VideoStatus.PUBLISHED.value)
            failed = sum(1 for v in vids if v.get("processing_status") == VideoStatus.FAILED.value)
            waiting_quota = sum(1 for v in vids if v.get("processing_status") == VideoStatus.WAITING_FOR_QUOTA.value)
            skipped = sum(1 for v in vids if v.get("processing_status") == VideoStatus.SKIPPED.value)
            total = len(batch.get("video_ids", []))
            remaining = total - (published + failed + waiting_quota + skipped)

            if total > 0 and (published + skipped) == total:
                status = "COMPLETED"
                completed_at = batch.get("completed_at") or utc_now_iso()
            elif waiting_quota > 0:
                status = "WAITING_FOR_QUOTA"
                completed_at = None
            elif remaining == 0 and failed > 0:
                status = "PARTIAL_FAILURE"
                completed_at = None
            elif published > 0 or failed > 0:
                status = "PROCESSING"
                completed_at = None
            else:
                status = batch.get("status", "QUEUED")
                completed_at = None

            batch["published_count"] = published
            batch["failed_count"] = failed
            batch["waiting_quota_count"] = waiting_quota
            batch["status"] = status
            batch["last_execution_at"] = utc_now_iso()
            batch["completed_at"] = completed_at
            doc["batches"][idx] = batch
            updated_batch = batch
            break

        if updated_batch is not None:
            self.db.save_batches_doc(doc)
        return updated_batch
