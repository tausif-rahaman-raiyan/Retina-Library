"""Publishes confirmed YouTube uploads into Retina Study Library's data/library.json."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..config import AppConfig
from ..database import DatabaseManager, VideoStatus
from ..logger import get_logger

logger = get_logger(__name__)


class WebsitePublisher:
    """Safely updates data/library.json with confirmed PUBLISHED YouTube lessons."""

    def __init__(self, config: AppConfig, db: DatabaseManager) -> None:
        self.config = config
        self.db = db
        self.library_path = Path(config.library_path)

    def _load_library(self) -> dict[str, Any]:
        if not self.library_path.exists():
            return {"libraryName": "Retina Study Library", "courses": []}
        return json.loads(self.library_path.read_text(encoding="utf-8"))

    def _write_library(self, library: dict[str, Any]) -> None:
        self.library_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(library, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".library-", suffix=".tmp", dir=str(self.library_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_name, self.library_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def sync_published_videos(self) -> dict[str, Any]:
        """Insert or update all PUBLISHED videos in data/library.json without duplicates."""
        library = self._load_library()
        courses = library.setdefault("courses", [])

        published_videos = [
            v
            for v in self.db.load_videos()
            if v.get("processing_status") == VideoStatus.PUBLISHED.value
            and v.get("youtube_id")
            and v.get("youtube_url")
        ]
        published_videos.sort(
            key=lambda v: (
                str(v.get("course_id", "")),
                str(v.get("subject_id", "")),
                str(v.get("chapter_id", "")),
                int(v.get("lesson_order", 0)),
            )
        )

        added = 0
        updated = 0

        for video in published_videos:
            course = self._ensure_course(courses, video)
            subject = self._ensure_subject(course, video)
            chapter = self._ensure_chapter(subject, video)
            videos_list = chapter.setdefault("videos", [])

            yt_id = str(video["youtube_id"])
            yt_url = str(video["youtube_url"])
            orig_url = str(video["original_url"])

            entry = {
                "title": video["lesson_title"],
                "youtubeVideoId": yt_id,
                "url": yt_url,
                "course": video["course_title"],
                "lesson": video["lesson_title"],
                "original_url": orig_url,
                "youtube_id": yt_id,
                "youtube_url": yt_url,
                "upload_date": video.get("published_at") or video.get("updated_at"),
                "lesson_order": int(video.get("lesson_order", 0)),
                "status": "published",
            }

            existing_idx = next(
                (
                    idx
                    for idx, item in enumerate(videos_list)
                    if item.get("youtubeVideoId") == yt_id
                    or item.get("youtube_id") == yt_id
                    or (orig_url and item.get("original_url") == orig_url)
                ),
                None,
            )

            if existing_idx is None:
                videos_list.append(entry)
                added += 1
            else:
                if videos_list[existing_idx] != entry:
                    videos_list[existing_idx] = entry
                    updated += 1

            # Preserve lesson ordering inside each chapter
            videos_list.sort(key=lambda item: int(item.get("lesson_order", 0)))

            if not video.get("website_published"):
                self.db.update_video(video["video_id"], {"website_published": True})

        self._write_library(library)
        result = {"added": added, "updated": updated, "total_published": len(published_videos)}
        logger.info(
            "Website library sync complete: added=%d updated=%d total_published=%d",
            added,
            updated,
            len(published_videos),
        )
        return result

    @staticmethod
    def _ensure_course(courses: list[dict[str, Any]], video: dict[str, Any]) -> dict[str, Any]:
        cid = video["course_id"]
        found = next((c for c in courses if c.get("id") == cid), None)
        if found is None:
            found = {
                "id": cid,
                "title": video["course_title"],
                "description": f"Automated lessons for {video['course_title']}",
                "subjects": [],
            }
            courses.append(found)
        return found

    @staticmethod
    def _ensure_subject(course: dict[str, Any], video: dict[str, Any]) -> dict[str, Any]:
        sid = video.get("subject_id") or "general"
        subjects = course.setdefault("subjects", [])
        found = next((s for s in subjects if s.get("id") == sid), None)
        if found is None:
            found = {
                "id": sid,
                "name": video.get("subject_name") or sid.replace("-", " ").title(),
                "icon": "📚",
                "chapters": [],
            }
            subjects.append(found)
        return found

    @staticmethod
    def _ensure_chapter(subject: dict[str, Any], video: dict[str, Any]) -> dict[str, Any]:
        chid = video.get("chapter_id") or "general"
        chapters = subject.setdefault("chapters", [])
        found = next((ch for ch in chapters if ch.get("id") == chid), None)
        if found is None:
            found = {
                "id": chid,
                "title": video.get("chapter_title") or "Lessons",
                "videos": [],
                "pdfs": [],
            }
            chapters.append(found)
        return found
