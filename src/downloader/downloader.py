"""Authorized remote video downloader using yt-dlp and FFmpeg."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import yt_dlp

from ..collector.link_validator import validate_authorized_url
from ..config import AppConfig
from ..logger import get_logger
from .video_validator import ValidationReport, validate_video_file

logger = get_logger(__name__)


class DownloadError(RuntimeError):
    """Raised when downloading or validating an authorized media asset fails."""


class VideoDownloader:
    """Downloads authorized video assets via yt-dlp to temporary storage and verifies integrity."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.tmp_dir = Path(config.tmp_dir)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)

    def download_video(self, video: dict[str, Any]) -> tuple[Path, dict[str, Any], ValidationReport]:
        video_id = str(video["video_id"])
        original_url = str(video["original_url"])

        url_check = validate_authorized_url(
            original_url,
            self.config.lsm.allowed_hosts,
            allow_query_params=bool(video.get("allow_query_params", False)),
        )
        if not url_check.valid:
            raise DownloadError(f"Blocked URL for {video_id}: {url_check.reason}")

        work_dir = self.tmp_dir / video_id
        work_dir.mkdir(parents=True, exist_ok=True)
        outtmpl = str(work_dir / f"{video_id}.%(ext)s")

        has_ffmpeg = shutil.which("ffmpeg") is not None
        ydl_opts: dict[str, Any] = {
            "outtmpl": outtmpl,
            "noplaylist": True,
            "continuedl": True,
            "retries": 3,
            "fragment_retries": 3,
            "socket_timeout": 30,
            "max_filesize": self.config.max_video_bytes,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        }
        if has_ffmpeg:
            ydl_opts["merge_output_format"] = "mp4"

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url_check.normalized_url, download=True)
                downloaded_path = Path(ydl.prepare_filename(info))
                if not downloaded_path.exists():
                    # If merged into .mp4 by FFmpeg, check .mp4 sibling
                    mp4_candidate = downloaded_path.with_suffix(".mp4")
                    if mp4_candidate.exists():
                        downloaded_path = mp4_candidate
                    else:
                        candidates = [p for p in work_dir.iterdir() if p.is_file() and not p.name.endswith(".part")]
                        if not candidates:
                            raise DownloadError("yt-dlp completed without producing an output file.")
                        downloaded_path = candidates[0]
        except yt_dlp.utils.DownloadError as exc:
            raise DownloadError(f"yt-dlp failed: {exc}") from exc
        except Exception as exc:  # noqa: BLE001
            raise DownloadError(f"Unexpected download failure: {exc}") from exc

        report = validate_video_file(downloaded_path, max_bytes=self.config.max_video_bytes)
        if not report.valid:
            self.cleanup_video_dir(video_id)
            raise DownloadError(report.reason or "Downloaded file failed validation.")

        metadata = {
            "title": info.get("title") or video.get("lesson_title"),
            "duration": report.duration_seconds or info.get("duration"),
            "size_bytes": report.size_bytes,
            "ext": downloaded_path.suffix.lstrip("."),
        }
        logger.info("Downloaded & validated %s (%d bytes).", video_id, report.size_bytes)
        return downloaded_path, metadata, report

    def cleanup_video_dir(self, video_id: str) -> None:
        target = self.tmp_dir / video_id
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
