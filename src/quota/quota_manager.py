"""YouTube Data API v3 quota tracker, error detector, and pause/reset scheduler."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..config import AppConfig
from ..database import DatabaseManager
from ..database.database import utc_now_iso
from ..logger import get_logger

logger = get_logger(__name__)

PT_ZONE = ZoneInfo("America/Los_Angeles")
QUOTA_ERROR_REASONS = {
    "quotaExceeded",
    "dailyLimitExceeded",
    "dailyLimitExceededUnreg",
    "uploadLimitExceeded",
    "rateLimitExceeded",
}


class QuotaExhaustedError(RuntimeError):
    """Raised when YouTube API quota is exhausted or insufficient for an operation."""


def current_pt_date_str(now_utc: datetime | None = None) -> str:
    now = now_utc or datetime.now(timezone.utc)
    return now.astimezone(PT_ZONE).date().isoformat()


def next_pt_midnight_utc_iso(now_utc: datetime | None = None) -> str:
    now = now_utc or datetime.now(timezone.utc)
    now_pt = now.astimezone(PT_ZONE)
    next_midnight_pt = datetime(
        now_pt.year,
        now_pt.month,
        now_pt.day,
        0,
        0,
        0,
        tzinfo=PT_ZONE,
    ) + timedelta(days=1)
    return next_midnight_pt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class QuotaManager:
    """Tracks API unit usage across runs without hardcoding or fabricating quota limits."""

    def __init__(self, config: AppConfig, db: DatabaseManager) -> None:
        self.config = config
        self.db = db

    def sync_window(self, *, now_utc: datetime | None = None) -> dict[str, Any]:
        """Reset daily counters automatically when a new Pacific Time quota day begins."""
        quota = self.db.load_quota()
        pt_today = current_pt_date_str(now_utc)
        configured_limit = self.config.youtube.daily_quota_units

        if configured_limit is not None:
            quota["configured_daily_limit"] = configured_limit

        if quota.get("quota_window_pt_date") != pt_today:
            quota["quota_window_pt_date"] = pt_today
            quota["units_used_today"] = 0
            quota["requests_today"] = 0
            quota["quota_exhausted"] = False
            quota["exhausted_at"] = None
            quota["reset_at"] = next_pt_midnight_utc_iso(now_utc)
            quota["last_quota_error"] = None
            self.db.save_quota(quota)
            logger.info("Initialized quota window for PT date %s.", pt_today)
        elif not quota.get("reset_at"):
            quota["reset_at"] = next_pt_midnight_utc_iso(now_utc)
            self.db.save_quota(quota)

        return quota

    def remaining_units(self, *, now_utc: datetime | None = None) -> int | None:
        quota = self.sync_window(now_utc=now_utc)
        if quota.get("quota_exhausted"):
            return 0
        limit = quota.get("configured_daily_limit")
        if limit is None:
            return None
        return max(0, int(limit) - int(quota.get("units_used_today", 0)))

    def can_afford_upload(self, *, now_utc: datetime | None = None) -> tuple[bool, str]:
        quota = self.sync_window(now_utc=now_utc)
        if quota.get("quota_exhausted"):
            return False, f"Quota marked exhausted until {quota.get('reset_at')}."
        limit = quota.get("configured_daily_limit")
        cost = self.config.youtube.upload_unit_cost
        if limit is not None:
            used = int(quota.get("units_used_today", 0))
            if used + cost > int(limit):
                return False, f"Remaining configured quota ({int(limit) - used} units) < upload cost ({cost} units)."
        return True, "Quota check passed."

    def record_api_usage(self, units: int, *, operation: str = "api_call") -> dict[str, Any]:
        quota = self.sync_window()
        quota["units_used_today"] = int(quota.get("units_used_today", 0)) + int(units)
        quota["requests_today"] = int(quota.get("requests_today", 0)) + 1
        quota["last_operation"] = operation
        self.db.save_quota(quota)
        return quota

    def mark_quota_exhausted(self, error_message: str, *, now_utc: datetime | None = None) -> dict[str, Any]:
        quota = self.sync_window(now_utc=now_utc)
        quota["quota_exhausted"] = True
        quota["exhausted_at"] = utc_now_iso()
        quota["reset_at"] = next_pt_midnight_utc_iso(now_utc)
        quota["last_quota_error"] = error_message
        self.db.save_quota(quota)
        logger.warning("YouTube API quota exhausted; next PT midnight reset at %s.", quota["reset_at"])
        return quota

    @staticmethod
    def is_quota_error(exc: Exception) -> bool:
        text = str(exc)
        for reason in QUOTA_ERROR_REASONS:
            if reason in text:
                return True
        content = getattr(exc, "content", None)
        if isinstance(content, (bytes, bytearray)):
            decoded = content.decode("utf-8", errors="ignore")
            if any(reason in decoded for reason in QUOTA_ERROR_REASONS):
                return True
        return False

    def is_quota_reset_due(self, *, now_utc: datetime | None = None) -> bool:
        now = now_utc or datetime.now(timezone.utc)
        quota = self.db.load_quota()
        if not quota.get("quota_exhausted"):
            return True
        pt_today = current_pt_date_str(now)
        if quota.get("quota_window_pt_date") != pt_today:
            return True
        reset_raw = quota.get("reset_at")
        if reset_raw:
            try:
                reset_dt = datetime.fromisoformat(reset_raw.replace("Z", "+00:00"))
                return now >= reset_dt
            except ValueError:
                return False
        return False
