"""Secret-redacting structured logger for automation workflows."""

from __future__ import annotations

import logging
import os
import re
from typing import Iterable

SECRET_ENV_KEYS = (
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "GOOGLE_REFRESH_TOKEN",
    "LSM_SESSION_SECRET",
    "LSM_USERNAME",
    "LSM_PASSWORD",
    "GITHUB_TOKEN",
    "DASHBOARD_ADMIN_PASSCODE",
    "YOUTUBE_CLIENT_ID",
    "YOUTUBE_CLIENT_SECRET",
    "YOUTUBE_REFRESH_TOKEN",
)


class SecretRedactingFilter(logging.Filter):
    """Redacts known secret environment values and common token patterns from logs."""

    def __init__(self, extra_secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = list(extra_secrets)

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        for key in SECRET_ENV_KEYS:
            val = os.getenv(key, "")
            if val and len(val) > 4:
                msg = msg.replace(val, "[REDACTED]")
        for sec in self._secrets:
            if sec and len(sec) > 4:
                msg = msg.replace(sec, "[REDACTED]")
        msg = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1[REDACTED]", msg, flags=re.IGNORECASE)
        msg = re.sub(r"(refresh_token|client_secret|access_token)=[^&\s]+", r"\1=[REDACTED]", msg, flags=re.IGNORECASE)
        record.msg = msg
        record.args = ()
        return True


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        handler.setFormatter(formatter)
        handler.addFilter(SecretRedactingFilter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger
