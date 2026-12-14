"""Authorized link collection and validation modules."""

from typing import Any

from .link_validator import LinkValidationResult, validate_authorized_url

__all__ = [
    "CollectorConfigurationError",
    "LSMCollector",
    "LinkValidationResult",
    "validate_authorized_url",
]


def __getattr__(name: str) -> Any:
    if name in ("CollectorConfigurationError", "LSMCollector"):
        from .lsm_collector import CollectorConfigurationError, LSMCollector

        return CollectorConfigurationError if name == "CollectorConfigurationError" else LSMCollector
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
