"""Remote video downloader (yt-dlp + FFmpeg) and integrity validator."""

from typing import Any

from .video_validator import ValidationReport, validate_video_file

__all__ = ["DownloadError", "ValidationReport", "VideoDownloader", "validate_video_file"]


def __getattr__(name: str) -> Any:
    if name in ("DownloadError", "VideoDownloader"):
        from .downloader import DownloadError, VideoDownloader

        return DownloadError if name == "DownloadError" else VideoDownloader
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
