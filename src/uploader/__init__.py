"""YouTube OAuth 2.0 authentication, metadata preparation, and resumable uploader."""

from .upload_metadata import build_upload_body
from .youtube_auth import YouTubeAuthError, build_youtube_client
from .youtube_uploader import UploadResult, YouTubeUploadError, YouTubeUploader

__all__ = [
    "UploadResult",
    "YouTubeAuthError",
    "YouTubeUploadError",
    "YouTubeUploader",
    "build_upload_body",
    "build_youtube_client",
]
