"""Resumable YouTube uploader with quota detection, idempotency, and transient retry handling."""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from ..config import AppConfig
from ..logger import get_logger
from ..quota import QuotaExhaustedError, QuotaManager
from .upload_metadata import build_upload_body
from .youtube_auth import build_youtube_client

logger = get_logger(__name__)

RETRIABLE_HTTP_CODES = {500, 502, 503, 504}


class YouTubeUploadError(RuntimeError):
    """Raised when an upload fails permanently or after transient retries."""


@dataclass(frozen=True)
class UploadResult:
    youtube_id: str
    youtube_url: str
    privacy_status: str


class YouTubeUploader:
    """Handles chunked resumable uploads to YouTube Data API v3."""

    def __init__(self, config: AppConfig, quota_manager: QuotaManager, client: Any | None = None) -> None:
        self.config = config
        self.quota_manager = quota_manager
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = build_youtube_client(self.config)
        return self._client

    def upload_file(self, video: dict[str, Any], file_path: Path) -> UploadResult:
        # Idempotency guard: never upload twice if already assigned a YouTube ID
        existing_id = video.get("youtube_id")
        if existing_id:
            return UploadResult(
                youtube_id=str(existing_id),
                youtube_url=f"https://www.youtube.com/watch?v={existing_id}",
                privacy_status=self.config.youtube.privacy_status,
            )

        affordable, reason = self.quota_manager.can_afford_upload()
        if not affordable:
            raise QuotaExhaustedError(reason)

        api = self._get_client()
        body = build_upload_body(video, self.config)
        media = MediaFileUpload(str(file_path), mimetype="video/*", chunksize=8 * 1024 * 1024, resumable=True)
        request = api.videos().insert(part="snippet,status", body=body, media_body=media)

        response: dict[str, Any] | None = None
        transient_attempt = 0
        max_chunk_retries = 6

        # Record API unit cost of videos.insert when upload request starts
        self.quota_manager.record_api_usage(self.config.youtube.upload_unit_cost, operation="videos.insert")

        while response is None:
            try:
                _, response = request.next_chunk()
                transient_attempt = 0
            except HttpError as exc:
                if self.quota_manager.is_quota_error(exc):
                    self.quota_manager.mark_quota_exhausted(str(exc))
                    raise QuotaExhaustedError(f"YouTube quota exhausted during upload: {exc}") from exc
                if exc.resp is not None and exc.resp.status in RETRIABLE_HTTP_CODES and transient_attempt < max_chunk_retries:
                    transient_attempt += 1
                    sleep_s = min(60.0, (2 ** transient_attempt) + random.uniform(0.1, 1.0))
                    logger.warning("Transient YouTube HTTP %s; resuming chunk in %.1fs.", exc.resp.status, sleep_s)
                    time.sleep(sleep_s)
                    continue
                raise YouTubeUploadError(f"YouTube API HTTP error: {exc}") from exc
            except (OSError, TimeoutError) as exc:
                if transient_attempt < max_chunk_retries:
                    transient_attempt += 1
                    sleep_s = min(60.0, (2 ** transient_attempt) + random.uniform(0.1, 1.0))
                    logger.warning("Network interruption during upload chunk (%s); retrying in %.1fs.", exc, sleep_s)
                    time.sleep(sleep_s)
                    continue
                raise YouTubeUploadError(f"Network failure during resumable upload: {exc}") from exc

        youtube_id = str((response or {}).get("id") or "").strip()
        if not youtube_id:
            raise YouTubeUploadError("YouTube API returned an empty video ID.")

        youtube_url = f"https://www.youtube.com/watch?v={youtube_id}"
        logger.info("Uploaded video %s -> %s", video["video_id"], youtube_url)
        return UploadResult(
            youtube_id=youtube_id,
            youtube_url=youtube_url,
            privacy_status=body["status"]["privacyStatus"],
        )
