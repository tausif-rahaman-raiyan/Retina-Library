"""Configurable YouTube upload metadata builder."""

from __future__ import annotations

from typing import Any

from ..config import AppConfig


def build_upload_body(video: dict[str, Any], config: AppConfig) -> dict[str, Any]:
    lesson_title = str(video.get("lesson_title") or "Untitled Lesson").strip()
    course_title = str(video.get("course_title") or "Retina Study Library").strip()
    subject_name = str(video.get("subject_name") or "").strip()
    chapter_title = str(video.get("chapter_title") or "").strip()

    desc_lines = [
        f"Course: {course_title}",
    ]
    if subject_name:
        desc_lines.append(f"Subject: {subject_name}")
    if chapter_title:
        desc_lines.append(f"Chapter: {chapter_title}")
    desc_lines.append(f"Lesson: {lesson_title}")

    tags: list[str] = list(config.youtube.default_tags)
    for candidate in (subject_name, chapter_title):
        if candidate and candidate not in tags:
            tags.append(candidate[:30])

    privacy = config.youtube.privacy_status
    if privacy not in ("private", "unlisted", "public"):
        privacy = "private"

    return {
        "snippet": {
            "title": lesson_title[:100],
            "description": "\n".join(desc_lines)[:5000],
            "tags": tags[:25],
            "categoryId": config.youtube.category_id,
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }
