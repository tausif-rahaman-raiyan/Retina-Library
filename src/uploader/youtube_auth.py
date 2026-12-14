"""OAuth 2.0 credential builder and token refresh for YouTube Data API v3."""

from __future__ import annotations

from typing import Any

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from ..config import AppConfig

YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"


class YouTubeAuthError(RuntimeError):
    """Raised when YouTube OAuth credentials are missing, expired, or rejected."""


def build_youtube_client(config: AppConfig) -> Any:
    yt = config.youtube
    missing = [
        name
        for name, val in (
            ("GOOGLE_CLIENT_ID", yt.client_id),
            ("GOOGLE_CLIENT_SECRET", yt.client_secret),
            ("GOOGLE_REFRESH_TOKEN", yt.refresh_token),
        )
        if not val
    ]
    if missing:
        raise YouTubeAuthError(f"Missing required YouTube OAuth secret(s): {', '.join(missing)}")

    creds = Credentials(
        token=None,
        refresh_token=yt.refresh_token,
        token_uri=yt.token_uri or "https://oauth2.googleapis.com/token",
        client_id=yt.client_id,
        client_secret=yt.client_secret,
        scopes=[YOUTUBE_UPLOAD_SCOPE],
    )
    try:
        creds.refresh(Request())
    except RefreshError as exc:
        raise YouTubeAuthError(f"Failed to refresh YouTube OAuth token: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        raise YouTubeAuthError(f"Unexpected OAuth refresh failure: {exc}") from exc

    return build("youtube", "v3", credentials=creds, cache_discovery=False)
