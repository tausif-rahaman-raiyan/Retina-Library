"""Automated tests for Retina Study Library video collection and YouTube publishing modules."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.collector import LSMCollector, validate_authorized_url
from src.config import AppConfig, LSMConfig, YouTubeConfig
from src.database import DatabaseManager, VideoStatus
from src.downloader.video_validator import validate_video_file
from src.main import run_process_batch
from src.queue import BatchManager, QueueManager
from src.quota import QuotaExhaustedError, QuotaManager
from src.uploader import YouTubeUploader
from src.website import WebsitePublisher


def make_test_config(tmp_path: Path, *, daily_quota: int | None = None) -> AppConfig:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    lib_path = data_dir / "library.json"
    lib_path.write_text(
        json.dumps(
            {
                "libraryName": "Retina Study Library",
                "courses": [
                    {
                        "id": "medical-admission-2026",
                        "title": "Medical Admission 2026",
                        "description": "Course",
                        "subjects": [{"id": "biology", "name": "Biology", "icon": "🧬", "chapters": []}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return AppConfig(
        root_dir=tmp_path,
        data_dir=data_dir,
        tmp_dir=tmp_path / "tmp",
        library_path=lib_path,
        batch_size=9,
        max_retries=3,
        retry_backoff_base_seconds=10,
        max_video_bytes=1024 * 1024 * 100,
        download_timeout_seconds=60,
        youtube=YouTubeConfig(
            client_id="client-id",
            client_secret="client-secret",
            refresh_token="refresh-token",
            token_uri="https://oauth2.googleapis.com/token",
            privacy_status="private",
            category_id="27",
            default_tags=["Retina"],
            upload_unit_cost=1600,
            status_check_unit_cost=1,
            daily_quota_units=daily_quota,
        ),
        lsm=LSMConfig(
            base_url="https://lsm.example.org",
            login_url="",
            catalog_url="",
            mode="json_manifest",
            allowed_hosts=["cdn.example.org", "lsm.example.org"],
            course_pages=[],
            pagination_param="page",
            max_pages=5,
            html_selectors={},
            session_secret="",
            username="",
            password="",
        ),
        default_course_id="medical-admission-2026",
        default_subject_id="biology",
    )


def test_url_validation_and_ssrf_and_drm():
    allowed = ["cdn.example.org"]
    assert validate_authorized_url("https://cdn.example.org/lessons/01.mp4", allowed).valid
    assert not validate_authorized_url("http://cdn.example.org/lessons/01.mp4", allowed).valid
    assert not validate_authorized_url("https://127.0.0.1/secret.mp4", ["127.0.0.1"]).valid
    assert not validate_authorized_url("https://evil.example.net/video.mp4", allowed).valid
    assert not validate_authorized_url("https://cdn.example.org/stream.mpd", allowed).valid
    assert not validate_authorized_url("https://user:pass@cdn.example.org/01.mp4", allowed).valid


def test_collector_deduplication_and_exact_9_batch_partitioning(tmp_path: Path):
    cfg = make_test_config(tmp_path)
    db = DatabaseManager(cfg.data_dir)
    collector = LSMCollector(cfg, db)
    batch_mgr = BatchManager(db, batch_size=9)

    entries = [
        {
            "course_id": "medical-admission-2026",
            "course_title": "Medical Admission 2026",
            "subject_id": "biology",
            "subject_name": "Biology",
            "chapter_id": "cell-biology",
            "chapter_title": "Cell Biology",
            "lesson_title": f"Lesson {i:02d}",
            "lesson_order": i,
            "original_url": f"https://cdn.example.org/videos/lesson-{i:02d}.mp4",
        }
        for i in range(1, 13)
    ]
    # Add duplicate URL
    entries.append(entries[0])

    res = collector.ingest_entries(entries)
    assert res["collected_new"] == 12
    assert res["duplicates_skipped"] == 1

    batch1 = batch_mgr.create_next_batch()
    assert batch1 is not None
    assert batch1["batch_number"] == 1
    assert batch1["total_videos"] == 9
    assert batch1["is_partial_final_batch"] is False

    # Mark batch 1 published so next batch can be created
    for vid in batch1["video_ids"]:
        db.update_video(vid, {"processing_status": VideoStatus.PUBLISHED.value})
    batch_mgr.refresh_batch_progress(1)

    batch2 = batch_mgr.create_next_batch()
    assert batch2 is not None
    assert batch2["batch_number"] == 2
    assert batch2["total_videos"] == 3
    assert batch2["is_partial_final_batch"] is True


def test_worker_lock_prevents_concurrent_double_processing(tmp_path: Path):
    cfg = make_test_config(tmp_path)
    db = DatabaseManager(cfg.data_dir)
    rec, _ = db.upsert_collected_video(
        {
            "course_id": "c1",
            "course_title": "Course 1",
            "lesson_id": "l1",
            "lesson_title": "Lesson 1",
            "original_url": "https://cdn.example.org/l1.mp4",
        }
    )
    vid = rec["video_id"]
    assert db.claim_video(vid, "worker-a") is True
    assert db.claim_video(vid, "worker-b") is False
    db.release_video_lock(vid, "worker-a")
    assert db.claim_video(vid, "worker-b") is True


def test_quota_manager_tracking_and_pt_reset(tmp_path: Path):
    cfg = make_test_config(tmp_path, daily_quota=3200)
    db = DatabaseManager(cfg.data_dir)
    quota_mgr = QuotaManager(cfg, db)

    day1 = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
    can, _ = quota_mgr.can_afford_upload(now_utc=day1)
    assert can is True

    quota_mgr.sync_window(now_utc=day1)
    quota_mgr.record_api_usage(1600, operation="videos.insert")
    quota_mgr.record_api_usage(1600, operation="videos.insert")

    can2, reason = quota_mgr.can_afford_upload(now_utc=day1)
    assert can2 is False
    assert "upload cost" in reason

    # Next PT day should reset window cleanly
    day2 = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)  # 01:00 PT on Dec 15
    assert quota_mgr.is_quota_reset_due(now_utc=day2) is True
    can3, _ = quota_mgr.can_afford_upload(now_utc=day2)
    assert can3 is True


def test_website_publisher_publishes_only_confirmed_videos_in_order(tmp_path: Path):
    cfg = make_test_config(tmp_path)
    db = DatabaseManager(cfg.data_dir)
    publisher = WebsitePublisher(cfg, db)

    v1, _ = db.upsert_collected_video(
        {
            "course_id": "medical-admission-2026",
            "course_title": "Medical Admission 2026",
            "subject_id": "biology",
            "subject_name": "Biology",
            "chapter_id": "genetics",
            "chapter_title": "Genetics",
            "lesson_id": "l2",
            "lesson_title": "Lesson 2",
            "lesson_order": 2,
            "original_url": "https://cdn.example.org/l2.mp4",
        }
    )
    v2, _ = db.upsert_collected_video(
        {
            "course_id": "medical-admission-2026",
            "course_title": "Medical Admission 2026",
            "subject_id": "biology",
            "subject_name": "Biology",
            "chapter_id": "genetics",
            "chapter_title": "Genetics",
            "lesson_id": "l1",
            "lesson_title": "Lesson 1",
            "lesson_order": 1,
            "original_url": "https://cdn.example.org/l1.mp4",
        }
    )
    v_pending, _ = db.upsert_collected_video(
        {
            "course_id": "medical-admission-2026",
            "course_title": "Medical Admission 2026",
            "subject_id": "biology",
            "subject_name": "Biology",
            "chapter_id": "genetics",
            "chapter_title": "Genetics",
            "lesson_id": "l3",
            "lesson_title": "Lesson 3 Pending",
            "lesson_order": 3,
            "original_url": "https://cdn.example.org/l3.mp4",
        }
    )

    db.update_video(
        v1["video_id"],
        {
            "processing_status": VideoStatus.PUBLISHED.value,
            "youtube_id": "yt_abc12345678",
            "youtube_url": "https://www.youtube.com/watch?v=yt_abc12345678",
        },
    )
    db.update_video(
        v2["video_id"],
        {
            "processing_status": VideoStatus.PUBLISHED.value,
            "youtube_id": "yt_def12345678",
            "youtube_url": "https://www.youtube.com/watch?v=yt_def12345678",
        },
    )

    res = publisher.sync_published_videos()
    assert res["added"] == 2

    # Idempotent second sync should add 0
    res2 = publisher.sync_published_videos()
    assert res2["added"] == 0

    lib = json.loads(cfg.library_path.read_text(encoding="utf-8"))
    chapter_videos = lib["courses"][0]["subjects"][0]["chapters"][0]["videos"]
    assert [x["lesson"] for x in chapter_videos] == ["Lesson 1", "Lesson 2"]
    assert all(x["status"] == "published" for x in chapter_videos)
    assert v_pending["lesson_title"] not in [x["lesson"] for x in chapter_videos]


def test_video_validator_checks_container_magic_and_empty_file(tmp_path: Path):
    empty_file = tmp_path / "empty.mp4"
    empty_file.write_bytes(b"")
    assert validate_video_file(empty_file, max_bytes=10_000).valid is False

    bad_file = tmp_path / "bad.mp4"
    bad_file.write_bytes(b"not-a-real-mp4-container")
    assert validate_video_file(bad_file, max_bytes=10_000).valid is False


def test_process_batch_pauses_cleanly_on_quota_exhaustion(tmp_path: Path):
    cfg = make_test_config(tmp_path)
    db = DatabaseManager(cfg.data_dir)
    quota_mgr = QuotaManager(cfg, db)
    batch_mgr = BatchManager(db, batch_size=9)
    queue_mgr = QueueManager(db)
    collector = LSMCollector(cfg, db)
    publisher = WebsitePublisher(cfg, db)

    collector.ingest_entries(
        [
            {
                "course_id": "medical-admission-2026",
                "course_title": "Medical Admission 2026",
                "lesson_title": "Lesson 1",
                "lesson_order": 1,
                "original_url": "https://cdn.example.org/l1.mp4",
            },
            {
                "course_id": "medical-admission-2026",
                "course_title": "Medical Admission 2026",
                "lesson_title": "Lesson 2",
                "lesson_order": 2,
                "original_url": "https://cdn.example.org/l2.mp4",
            },
        ]
    )

    fake_file = tmp_path / "tmp" / "sample.mp4"
    fake_file.parent.mkdir(parents=True, exist_ok=True)
    fake_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 100)

    downloader = MagicMock()
    downloader.download_video.return_value = (fake_file, {}, MagicMock(size_bytes=124))

    uploader = MagicMock(spec=YouTubeUploader)
    uploader.upload_file.side_effect = QuotaExhaustedError("quotaExceeded")

    result = run_process_batch(cfg, db, batch_mgr, queue_mgr, quota_mgr, downloader, uploader, publisher)
    assert result["status"] == "waiting_for_quota"
    assert queue_mgr.is_paused() is True
    videos = db.load_videos()
    assert all(v["processing_status"] == VideoStatus.WAITING_FOR_QUOTA.value for v in videos)
