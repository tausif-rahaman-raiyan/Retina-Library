"""CLI orchestrator for Retina Study Library automated video pipeline."""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from .config import AppConfig, load_config
from .database import DatabaseManager, VideoStatus
from .database.database import utc_now_iso
from .logger import get_logger
from .queue import BatchManager, QueueManager
from .quota import QuotaExhaustedError, QuotaManager
from .website import WebsitePublisher

logger = get_logger(__name__)


def build_status_snapshot(config: AppConfig, db: DatabaseManager, quota_mgr: QuotaManager) -> dict[str, Any]:
    videos = db.load_videos()
    batches_doc = db.load_batches_doc()
    queue_doc = db.load_queue()
    quota_doc = quota_mgr.sync_window()
    system_state = db.load_system_state()

    counts = {status.value: 0 for status in VideoStatus}
    for v in videos:
        st = v.get("processing_status", VideoStatus.PENDING.value)
        counts[st] = counts.get(st, 0) + 1

    batches = batches_doc.get("batches", [])
    completed_batches = sum(1 for b in batches if b.get("status") == "COMPLETED")

    return {
        "overview": {
            "total_collected": len(videos),
            "total_processed": counts[VideoStatus.PUBLISHED.value] + counts[VideoStatus.FAILED.value] + counts[VideoStatus.SKIPPED.value],
            "total_published": counts[VideoStatus.PUBLISHED.value],
            "pending": counts[VideoStatus.PENDING.value] + counts[VideoStatus.COLLECTED.value] + counts[VideoStatus.DOWNLOADED.value] + counts[VideoStatus.WAITING_FOR_QUOTA.value],
            "failed": counts[VideoStatus.FAILED.value],
            "waiting_for_quota": counts[VideoStatus.WAITING_FOR_QUOTA.value],
            "current_batch": queue_doc.get("current_batch_number"),
            "completed_batches": completed_batches,
            "total_batches": len(batches),
        },
        "batches": batches,
        "videos": videos,
        "queue": queue_doc,
        "quota": quota_doc,
        "system_state": system_state,
        "config_summary": {
            "batch_size": config.batch_size,
            "max_retries": config.max_retries,
            "privacy_status": config.youtube.privacy_status,
            "lsm_configured": bool(config.lsm.catalog_url or config.lsm.course_pages),
            "youtube_oauth_configured": bool(
                config.youtube.client_id and config.youtube.client_secret and config.youtube.refresh_token
            ),
        },
    }


def run_process_batch(
    config: AppConfig,
    db: DatabaseManager,
    batch_mgr: BatchManager,
    queue_mgr: QueueManager,
    quota_mgr: QuotaManager,
    downloader: Any,
    uploader: Any,
    publisher: WebsitePublisher,
    *,
    worker_id: str | None = None,
) -> dict[str, Any]:
    """Process the active batch (up to 9 videos), handling quota pauses and publishing results."""
    from .downloader.downloader import DownloadError
    from .uploader.youtube_auth import YouTubeAuthError
    from .uploader.youtube_uploader import YouTubeUploadError

    worker = worker_id or f"gha-{os.getenv('GITHUB_RUN_ID', 'local')}-{uuid.uuid4().hex[:8]}"

    if queue_mgr.is_paused():
        reason = db.load_system_state().get("pause_reason") or "Automation is paused."
        db.record_event("process_batch", "paused", reason)
        return {"status": "paused", "reason": reason, "processed": 0, "published": 0, "has_more": False}

    affordable, quota_reason = quota_mgr.can_afford_upload()
    if not affordable:
        queue_mgr.pause(f"Quota unavailable: {quota_reason}")
        db.record_event("process_batch", "waiting_for_quota", quota_reason)
        return {"status": "waiting_for_quota", "reason": quota_reason, "processed": 0, "published": 0, "has_more": True}

    batch = batch_mgr.get_active_batch() or batch_mgr.create_next_batch()
    if batch is None:
        db.record_event("process_batch", "idle", "No eligible videos pending in queue.")
        return {"status": "idle", "processed": 0, "published": 0, "has_more": False}

    batch_num = int(batch["batch_number"])
    pending = queue_mgr.sync_pending_queue(batch_num)
    if not pending:
        batch_mgr.refresh_batch_progress(batch_num)
        next_batch = batch_mgr.create_next_batch()
        if next_batch is None:
            return {"status": "idle", "processed": 0, "published": 0, "has_more": False}
        batch = next_batch
        batch_num = int(batch["batch_number"])
        pending = queue_mgr.sync_pending_queue(batch_num)

    processed = 0
    published = 0
    failed = 0
    quota_stopped = False

    for idx, video in enumerate(pending):
        vid = video["video_id"]
        can_upload, q_reason = quota_mgr.can_afford_upload()
        if not can_upload:
            remaining_ids = [v["video_id"] for v in pending[idx:]]
            queue_mgr.mark_waiting_for_quota(remaining_ids, q_reason)
            queue_mgr.pause(q_reason)
            quota_stopped = True
            break

        if not db.claim_video(vid, worker):
            logger.info("Skipping %s; already locked or published by another worker.", vid)
            continue

        downloaded_path: Path | None = None
        try:
            # Skip download/upload if already published idempotently
            fresh = db.get_video(vid) or video
            if fresh.get("youtube_id"):
                db.update_video(
                    vid,
                    {
                        "processing_status": VideoStatus.PUBLISHED.value,
                        "upload_status": VideoStatus.PUBLISHED.value,
                        "last_error": None,
                    },
                )
                published += 1
                processed += 1
                continue

            db.update_video(
                vid,
                {
                    "processing_status": VideoStatus.DOWNLOADING.value,
                    "download_status": VideoStatus.DOWNLOADING.value,
                },
            )
            downloaded_path, _meta, _report = downloader.download_video(fresh)
            db.update_video(
                vid,
                {
                    "processing_status": VideoStatus.DOWNLOADED.value,
                    "download_status": VideoStatus.DOWNLOADED.value,
                },
            )

            db.update_video(
                vid,
                {
                    "processing_status": VideoStatus.UPLOADING.value,
                    "upload_status": VideoStatus.UPLOADING.value,
                },
            )
            result = uploader.upload_file(fresh, downloaded_path)
            db.update_video(
                vid,
                {
                    "youtube_id": result.youtube_id,
                    "youtube_url": result.youtube_url,
                    "processing_status": VideoStatus.PUBLISHED.value,
                    "upload_status": VideoStatus.PUBLISHED.value,
                    "published_at": utc_now_iso(),
                    "last_error": None,
                },
            )
            published += 1
            processed += 1
        except QuotaExhaustedError as exc:
            remaining_ids = [v["video_id"] for v in pending[idx:]]
            queue_mgr.mark_waiting_for_quota(remaining_ids, str(exc))
            queue_mgr.pause(str(exc))
            quota_stopped = True
            db.record_event("process_batch", "waiting_for_quota", f"Paused on batch {batch_num}", error=str(exc))
            break
        except DownloadError as exc:
            queue_mgr.record_failure(vid, str(exc), stage="download")
            failed += 1
            processed += 1
        except (YouTubeAuthError, YouTubeUploadError) as exc:
            queue_mgr.record_failure(vid, str(exc), stage="upload")
            failed += 1
            processed += 1
            if isinstance(exc, YouTubeAuthError):
                queue_mgr.pause(str(exc))
                break
        finally:
            downloader.cleanup_video_dir(vid)
            db.release_video_lock(vid, worker)

    if published > 0:
        publisher.sync_published_videos()

    batch_state = batch_mgr.refresh_batch_progress(batch_num)
    queue_mgr.sync_pending_queue(batch_num)

    # Determine if more batches or unbatched items remain
    remaining_unbatched = any(
        v.get("batch_number") is None and v.get("processing_status") in (VideoStatus.COLLECTED.value, VideoStatus.PENDING.value)
        for v in db.load_videos()
    )
    has_more = (not quota_stopped) and (
        remaining_unbatched or (batch_state is not None and batch_state.get("status") in ("QUEUED", "PROCESSING"))
    )

    status_label = "waiting_for_quota" if quota_stopped else "completed"
    db.record_event(
        "process_batch",
        status_label,
        f"Batch {batch_num:03d}: processed={processed}, published={published}, failed={failed}",
    )
    return {
        "status": status_label,
        "batch_number": batch_num,
        "processed": processed,
        "published": published,
        "failed": failed,
        "has_more": has_more,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Retina Study Library Automation CLI")
    parser.add_argument(
        "command",
        choices=[
            "collect",
            "create-batch",
            "process-batch",
            "publish-website",
            "check-quota",
            "retry-failed",
            "pause",
            "resume",
            "status",
        ],
    )
    parser.add_argument("--reason", default="Paused manually", help="Reason when pausing automation")
    parser.add_argument("--force", action="store_true", help="Force retry even if max retries reached")
    parser.add_argument("--manifest", help="Optional path to an authorized JSON manifest for collection")
    args = parser.parse_args(argv)

    config = load_config()
    db = DatabaseManager(config.data_dir)
    quota_mgr = QuotaManager(config, db)
    batch_mgr = BatchManager(db, batch_size=config.batch_size)
    queue_mgr = QueueManager(db, max_retries=config.max_retries, backoff_base_seconds=config.retry_backoff_base_seconds)
    publisher = WebsitePublisher(config, db)

    if args.command == "collect":
        from .collector import CollectorConfigurationError, LSMCollector

        collector = LSMCollector(config, db)
        try:
            if args.manifest:
                payload = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
                entries = payload if isinstance(payload, list) else payload.get("lessons", [])
                res = collector.ingest_entries(entries)
            else:
                res = collector.collect()
            db.record_event("collect_links", "completed", f"Collected {res['collected_new']} new video(s).")
            print(json.dumps(res, indent=2))
            return 0
        except CollectorConfigurationError as exc:
            db.record_event("collect_links", "failed", "LSM configuration missing", error=str(exc))
            print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
            return 2

    if args.command == "create-batch":
        batch = batch_mgr.create_next_batch()
        print(json.dumps({"batch": batch}, indent=2))
        return 0

    if args.command == "process-batch":
        from .downloader import VideoDownloader
        from .uploader import YouTubeUploader

        downloader = VideoDownloader(config)
        uploader = YouTubeUploader(config, quota_mgr)
        res = run_process_batch(config, db, batch_mgr, queue_mgr, quota_mgr, downloader, uploader, publisher)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "publish-website":
        res = publisher.sync_published_videos()
        db.record_event("publish_website", "completed", f"Synced website library ({res['added']} added, {res['updated']} updated).")
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "check-quota":
        reset_due = quota_mgr.is_quota_reset_due()
        quota_doc = quota_mgr.sync_window()
        requeued = 0
        resumed = False
        if reset_due and not quota_doc.get("quota_exhausted"):
            requeued = queue_mgr.requeue_quota_waiting()
            state = db.load_system_state()
            if state.get("paused") and "quota" in str(state.get("pause_reason", "")).lower():
                queue_mgr.resume()
                resumed = True
        can_upload, msg = quota_mgr.can_afford_upload()
        db.record_event("quota_monitor", "completed", msg)
        print(
            json.dumps(
                {
                    "can_upload": can_upload,
                    "message": msg,
                    "requeued_waiting": requeued,
                    "resumed": resumed,
                    "quota": quota_doc,
                },
                indent=2,
            )
        )
        return 0

    if args.command == "retry-failed":
        count = queue_mgr.retry_failed_videos(force=args.force)
        print(json.dumps({"requeued": count}, indent=2))
        return 0

    if args.command == "pause":
        state = queue_mgr.pause(args.reason)
        print(json.dumps(state, indent=2))
        return 0

    if args.command == "resume":
        state = queue_mgr.resume()
        print(json.dumps(state, indent=2))
        return 0

    if args.command == "status":
        print(json.dumps(build_status_snapshot(config, db, quota_mgr), indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
