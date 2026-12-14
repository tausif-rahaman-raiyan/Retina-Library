"""Configuration loader combining config JSON and environment variables without exposing secrets."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = ROOT_DIR / "config" / "config.json"
EXAMPLE_CONFIG_PATH = ROOT_DIR / "config" / "config.example.json"


def _parse_int(value: str | None, default: int | None) -> int | None:
    if value is None or value.strip() == "":
        return default
    return int(value.strip())


def _parse_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip().lower() for item in value.split(",") if item.strip()]


@dataclass(frozen=True)
class YouTubeConfig:
    client_id: str
    client_secret: str
    refresh_token: str
    token_uri: str
    privacy_status: str
    category_id: str
    default_tags: list[str]
    upload_unit_cost: int
    status_check_unit_cost: int
    daily_quota_units: int | None


@dataclass(frozen=True)
class LSMConfig:
    base_url: str
    login_url: str
    catalog_url: str
    mode: str
    allowed_hosts: list[str]
    course_pages: list[dict[str, Any]]
    pagination_param: str
    max_pages: int
    html_selectors: dict[str, str]
    session_secret: str
    username: str
    password: str


@dataclass(frozen=True)
class AppConfig:
    root_dir: Path
    data_dir: Path
    tmp_dir: Path
    library_path: Path
    batch_size: int
    max_retries: int
    retry_backoff_base_seconds: int
    max_video_bytes: int
    download_timeout_seconds: int
    youtube: YouTubeConfig
    lsm: LSMConfig
    default_course_id: str
    default_subject_id: str
    raw: dict[str, Any] = field(default_factory=dict)


def load_config(config_path: Path | None = None) -> AppConfig:
    target = config_path or (DEFAULT_CONFIG_PATH if DEFAULT_CONFIG_PATH.exists() else EXAMPLE_CONFIG_PATH)
    raw: dict[str, Any] = {}
    if target.exists():
        raw = json.loads(target.read_text(encoding="utf-8"))

    yt_raw = raw.get("youtube", {})
    lsm_raw = raw.get("lsm", {})
    web_raw = raw.get("website", {})

    privacy = (os.getenv("YOUTUBE_PRIVACY_STATUS") or yt_raw.get("privacy_status") or "private").strip().lower()
    if privacy not in ("private", "unlisted", "public"):
        privacy = "private"

    env_hosts = _parse_csv(os.getenv("SOURCE_ALLOWED_HOSTS"))
    cfg_hosts = [str(h).strip().lower() for h in lsm_raw.get("allowed_hosts", []) if str(h).strip()]
    allowed_hosts = sorted(set(env_hosts + cfg_hosts))

    quota_env = _parse_int(os.getenv("YOUTUBE_DAILY_QUOTA_UNITS"), None)
    quota_cfg = yt_raw.get("daily_quota_units")
    daily_quota = quota_env if quota_env is not None else (int(quota_cfg) if quota_cfg is not None else None)

    data_dir = ROOT_DIR / "data"
    tmp_dir = ROOT_DIR / "tmp"
    lib_rel = web_raw.get("library_path", "data/library.json")
    library_path = (ROOT_DIR / lib_rel).resolve()

    return AppConfig(
        root_dir=ROOT_DIR,
        data_dir=data_dir,
        tmp_dir=tmp_dir,
        library_path=library_path,
        batch_size=int(os.getenv("BATCH_SIZE") or raw.get("batch_size") or 9),
        max_retries=int(os.getenv("MAX_RETRIES") or raw.get("max_retries") or 3),
        retry_backoff_base_seconds=int(raw.get("retry_backoff_base_seconds") or 300),
        max_video_bytes=int(os.getenv("MAX_VIDEO_BYTES") or raw.get("max_video_bytes") or 8 * 1024**3),
        download_timeout_seconds=int(raw.get("download_timeout_seconds") or 1800),
        youtube=YouTubeConfig(
            client_id=os.getenv("GOOGLE_CLIENT_ID", "").strip(),
            client_secret=os.getenv("GOOGLE_CLIENT_SECRET", "").strip(),
            refresh_token=os.getenv("GOOGLE_REFRESH_TOKEN", "").strip(),
            token_uri=os.getenv("GOOGLE_TOKEN_URI", "https://oauth2.googleapis.com/token").strip(),
            privacy_status=privacy,
            category_id=str(os.getenv("YOUTUBE_CATEGORY_ID") or yt_raw.get("category_id") or "27").strip(),
            default_tags=[str(t) for t in yt_raw.get("default_tags", ["Retina Study Library"])],
            upload_unit_cost=int(yt_raw.get("upload_unit_cost") or 1600),
            status_check_unit_cost=int(yt_raw.get("status_check_unit_cost") or 1),
            daily_quota_units=daily_quota,
        ),
        lsm=LSMConfig(
            base_url=(os.getenv("LSM_BASE_URL") or lsm_raw.get("base_url") or "").strip(),
            login_url=(os.getenv("LSM_LOGIN_URL") or lsm_raw.get("login_url") or "").strip(),
            catalog_url=(os.getenv("LSM_COURSE_CATALOG_URL") or lsm_raw.get("catalog_url") or "").strip(),
            mode=str(lsm_raw.get("mode") or "json_manifest"),
            allowed_hosts=allowed_hosts,
            course_pages=list(lsm_raw.get("course_pages", [])),
            pagination_param=str(lsm_raw.get("pagination_param") or "page"),
            max_pages=int(lsm_raw.get("max_pages") or 25),
            html_selectors=dict(lsm_raw.get("html_selectors", {})),
            session_secret=os.getenv("LSM_SESSION_SECRET", "").strip(),
            username=os.getenv("LSM_USERNAME", "").strip(),
            password=os.getenv("LSM_PASSWORD", "").strip(),
        ),
        default_course_id=str(web_raw.get("default_course_id") or "medical-admission-2026"),
        default_subject_id=str(web_raw.get("default_subject_id") or "biology"),
        raw=raw,
    )
