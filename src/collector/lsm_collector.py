"""Authorized LSM video link collector supporting JSON manifests and paginated HTML pages."""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

from ..config import AppConfig
from ..database import DatabaseManager
from ..logger import get_logger
from .link_validator import validate_authorized_url

logger = get_logger(__name__)


class CollectorConfigurationError(RuntimeError):
    """Raised when required LSM endpoint configuration is missing."""


def _slugify(value: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    if cleaned:
        return cleaned[:64]
    digest = hashlib.sha1((value or fallback).encode("utf-8")).hexdigest()[:10]
    return f"{fallback}-{digest}"


def _append_page_param(url: str, param: str, page: int) -> str:
    parsed = urlparse(url)
    query = parsed.query
    addition = urlencode({param: page})
    new_query = f"{query}&{addition}" if query else addition
    return urlunparse(parsed._replace(query=new_query))


class LSMCollector:
    """Collects authorized course video links while preserving course/lesson metadata and order."""

    def __init__(self, config: AppConfig, db: DatabaseManager) -> None:
        self.config = config
        self.db = db

    def _build_session(self) -> requests.Session:
        session = requests.Session()
        session.headers.update({"User-Agent": "RetinaStudyLibrary-Collector/1.0"})
        if self.config.lsm.session_secret:
            session.headers.update({"Authorization": f"Bearer {self.config.lsm.session_secret}"})
            return session

        if self.config.lsm.login_url and self.config.lsm.username and self.config.lsm.password:
            login_check = validate_authorized_url(
                self.config.lsm.login_url,
                self.config.lsm.allowed_hosts,
                allow_query_params=True,
            )
            if not login_check.valid:
                raise CollectorConfigurationError(f"Invalid LSM login URL: {login_check.reason}")

            resp = session.post(
                login_check.normalized_url,
                json={
                    "username": self.config.lsm.username,
                    "email": self.config.lsm.username,
                    "password": self.config.lsm.password,
                },
                timeout=20,
                allow_redirects=False,
            )
            resp.raise_for_status()
            try:
                body = resp.json()
                token = (
                    body.get("access_token")
                    or body.get("token")
                    or (body.get("data") or {}).get("access_token")
                    or (body.get("data") or {}).get("token")
                )
                if token:
                    session.headers.update({"Authorization": f"Bearer {token}"})
            except ValueError:
                # Cookie-based session stored in requests.Session cookies automatically
                pass
        return session

    def collect(self, *, max_new_links: int | None = None) -> dict[str, Any]:
        """Collect links from configured authorized LSM source(s)."""
        lsm = self.config.lsm
        if not lsm.allowed_hosts:
            raise CollectorConfigurationError(
                "Missing SOURCE_ALLOWED_HOSTS. Configure approved LSM/media hostnames before collecting."
            )

        entries: list[dict[str, Any]] = []
        if lsm.catalog_url:
            entries.extend(self._collect_from_json_catalog(lsm.catalog_url))
        if lsm.course_pages:
            entries.extend(self._collect_from_course_pages(lsm.course_pages))

        if not lsm.catalog_url and not lsm.course_pages:
            raise CollectorConfigurationError(
                "Missing LSM_COURSE_CATALOG_URL or config.lsm.course_pages. "
                "Provide your authorized LSM JSON catalog URL or course page definitions."
            )

        return self.ingest_entries(entries, max_new_links=max_new_links)

    def ingest_entries(
        self,
        entries: list[dict[str, Any]],
        *,
        max_new_links: int | None = None,
    ) -> dict[str, Any]:
        """Validate, deduplicate, and persist collected entries in lesson order."""
        collected = 0
        duplicates = 0
        rejected: list[dict[str, str]] = []

        for idx, item in enumerate(entries, start=1):
            if max_new_links is not None and collected >= max_new_links:
                break

            raw_url = str(item.get("original_url") or item.get("url") or "").strip()
            allow_query = bool(item.get("allow_query_params", False))
            validation = validate_authorized_url(
                raw_url,
                self.config.lsm.allowed_hosts,
                allow_query_params=allow_query,
            )
            if not validation.valid:
                rejected.append({"url": raw_url, "reason": validation.reason or "Invalid URL"})
                continue

            course_title = str(item.get("course_title") or item.get("course") or "Retina Course").strip()
            course_id = str(item.get("course_id") or self.config.default_course_id or _slugify(course_title, "course"))
            subject_name = str(item.get("subject_name") or item.get("subject") or "General").strip()
            subject_id = str(item.get("subject_id") or self.config.default_subject_id or _slugify(subject_name, "subject"))
            chapter_title = str(item.get("chapter_title") or item.get("chapter") or course_title).strip()
            chapter_id = str(item.get("chapter_id") or _slugify(chapter_title, "chapter"))
            lesson_title = str(item.get("lesson_title") or item.get("title") or f"Lesson {idx}").strip()
            lesson_id = str(item.get("lesson_id") or _slugify(f"{chapter_id}-{lesson_title}-{idx}", "lesson"))
            lesson_order = int(item.get("lesson_order") or idx)

            _, created = self.db.upsert_collected_video(
                {
                    "course_id": course_id,
                    "course_title": course_title,
                    "subject_id": subject_id,
                    "subject_name": subject_name,
                    "chapter_id": chapter_id,
                    "chapter_title": chapter_title,
                    "lesson_id": lesson_id,
                    "lesson_title": lesson_title,
                    "lesson_order": lesson_order,
                    "original_url": validation.normalized_url,
                }
            )
            if created:
                collected += 1
            else:
                duplicates += 1

        summary = {
            "scanned": len(entries),
            "collected_new": collected,
            "duplicates_skipped": duplicates,
            "rejected": rejected,
        }
        logger.info(
            "Link collection complete: scanned=%d new=%d duplicates=%d rejected=%d",
            summary["scanned"],
            summary["collected_new"],
            summary["duplicates_skipped"],
            len(rejected),
        )
        return summary

    def _collect_from_json_catalog(self, catalog_url: str) -> list[dict[str, Any]]:
        check = validate_authorized_url(
            catalog_url,
            self.config.lsm.allowed_hosts,
            allow_query_params=True,
        )
        if not check.valid:
            raise CollectorConfigurationError(f"Invalid LSM catalog URL: {check.reason}")

        session = self._build_session()
        collected: list[dict[str, Any]] = []
        next_url: str | None = check.normalized_url
        pages = 0

        while next_url and pages < self.config.lsm.max_pages:
            pages += 1
            resp = session.get(next_url, timeout=20, allow_redirects=False)
            if resp.is_redirect:
                raise CollectorConfigurationError("Redirects are disabled on LSM catalog fetches.")
            resp.raise_for_status()
            payload = resp.json()

            courses = payload.get("courses") if isinstance(payload, dict) else payload
            if not isinstance(courses, list):
                raise CollectorConfigurationError("Unsupported LSM JSON catalog structure; expected list or {courses: []}.")

            for course in courses:
                c_id = course.get("id") or self.config.default_course_id
                c_title = course.get("title") or course.get("name") or "Course"
                for lesson_idx, lesson in enumerate(course.get("lessons", []), start=1):
                    collected.append(
                        {
                            "course_id": c_id,
                            "course_title": c_title,
                            "subject_id": lesson.get("subject_id") or course.get("subject_id") or self.config.default_subject_id,
                            "subject_name": lesson.get("subject_name") or course.get("subject_name") or "General",
                            "chapter_id": lesson.get("chapter_id") or _slugify(lesson.get("chapter_title", "general")),
                            "chapter_title": lesson.get("chapter_title") or c_title,
                            "lesson_id": lesson.get("id") or _slugify(lesson.get("title", f"lesson-{lesson_idx}")),
                            "lesson_title": lesson.get("title") or f"Lesson {lesson_idx}",
                            "lesson_order": lesson.get("order") or lesson_idx,
                            "original_url": lesson.get("video_url") or lesson.get("url"),
                        }
                    )

            next_candidate = payload.get("next_page_url") if isinstance(payload, dict) else None
            if next_candidate:
                next_check = validate_authorized_url(
                    str(next_candidate),
                    self.config.lsm.allowed_hosts,
                    allow_query_params=True,
                )
                next_url = next_check.normalized_url if next_check.valid else None
            else:
                next_url = None

        return collected

    def _collect_from_course_pages(self, course_pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        session = self._build_session()
        selectors = self.config.lsm.html_selectors
        lesson_sel = selectors.get("lesson_item", ".lesson-item, [data-lesson]")
        title_sel = selectors.get("lesson_title", ".lesson-title, a")
        link_sel = selectors.get("video_link", "a[href], video source[src], [data-video-url]")
        course_sel = selectors.get("course_title", "h1, .course-title")

        collected: list[dict[str, Any]] = []
        order_counter = 0

        for page_cfg in course_pages:
            base_page_url = str(page_cfg.get("url") or "").strip()
            check = validate_authorized_url(
                base_page_url,
                self.config.lsm.allowed_hosts,
                allow_query_params=True,
            )
            if not check.valid:
                logger.warning("Skipping course page '%s': %s", base_page_url, check.reason)
                continue

            max_pages = int(page_cfg.get("max_pages") or self.config.lsm.max_pages)
            paginated = bool(page_cfg.get("paginated", False))
            seen_page_urls: set[str] = set()

            for page_num in range(1, (max_pages + 1) if paginated else 2):
                target_url = (
                    _append_page_param(check.normalized_url, self.config.lsm.pagination_param, page_num)
                    if paginated and page_num > 1
                    else check.normalized_url
                )
                resp = session.get(target_url, timeout=20, allow_redirects=False)
                if resp.is_redirect or resp.status_code == 404:
                    break
                resp.raise_for_status()

                soup = BeautifulSoup(resp.text, "html.parser")
                course_title_el = soup.select_one(course_sel)
                course_title = (
                    page_cfg.get("course_title")
                    or (course_title_el.get_text(strip=True) if course_title_el else "")
                    or "Retina Course"
                )

                lesson_nodes = soup.select(lesson_sel)
                if not lesson_nodes:
                    break

                new_on_page = 0
                for node in lesson_nodes:
                    link_el = node.select_one(link_sel) or (node if node.name == "a" else None)
                    if not link_el:
                        continue
                    raw_href = (
                        link_el.get("data-video-url")
                        or link_el.get("src")
                        or link_el.get("href")
                        or ""
                    ).strip()
                    if not raw_href:
                        continue
                    resolved = urljoin(target_url, raw_href)
                    if resolved in seen_page_urls:
                        continue
                    seen_page_urls.add(resolved)
                    new_on_page += 1
                    order_counter += 1

                    title_el = node.select_one(title_sel)
                    lesson_title = (
                        (title_el.get_text(strip=True) if title_el else "")
                        or link_el.get_text(strip=True)
                        or f"Lesson {order_counter}"
                    )
                    collected.append(
                        {
                            "course_id": page_cfg.get("course_id") or self.config.default_course_id,
                            "course_title": course_title,
                            "subject_id": page_cfg.get("subject_id") or self.config.default_subject_id,
                            "subject_name": page_cfg.get("subject_name") or "General",
                            "chapter_id": page_cfg.get("chapter_id") or _slugify(course_title),
                            "chapter_title": page_cfg.get("chapter_title") or course_title,
                            "lesson_id": _slugify(f"{lesson_title}-{order_counter}"),
                            "lesson_title": lesson_title,
                            "lesson_order": order_counter,
                            "original_url": resolved,
                        }
                    )

                if not new_on_page:
                    break

        return collected
