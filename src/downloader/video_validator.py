"""Video file integrity, container header, size, and ffprobe stream validator."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

SUPPORTED_EXTENSIONS = {".mp4", ".m4v", ".mov", ".webm", ".mkv"}


@dataclass(frozen=True)
class ValidationReport:
    valid: bool
    size_bytes: int
    duration_seconds: float | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    reason: str | None = None


def _has_valid_container_magic(path: Path) -> bool:
    with path.open("rb") as fh:
        header = fh.read(32)
    if len(header) < 12:
        return False
    # ISO Base Media (MP4/M4V/MOV): 'ftyp' at offset 4
    if header[4:8] == b"ftyp":
        return True
    # EBML (MKV/WebM)
    if header[:4] == b"\x1a\x45\xdf\xa3":
        return True
    # AVI / RIFF fallback
    if header[:4] == b"RIFF" and header[8:12] == b"AVI ":
        return True
    return False


def validate_video_file(file_path: Path, *, max_bytes: int) -> ValidationReport:
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        return ValidationReport(False, 0, reason="Downloaded file does not exist.")

    size = path.stat().st_size
    if size <= 0:
        return ValidationReport(False, 0, reason="Downloaded file is empty (0 bytes).")

    if size > max_bytes:
        return ValidationReport(False, size, reason=f"File size ({size} bytes) exceeds MAX_VIDEO_BYTES ({max_bytes}).")

    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        return ValidationReport(False, size, reason=f"Unsupported video file extension: {path.suffix}")

    if not _has_valid_container_magic(path):
        return ValidationReport(False, size, reason="Invalid or corrupted video container header.")

    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin:
        try:
            proc = subprocess.run(
                [
                    ffprobe_bin,
                    "-v",
                    "error",
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if proc.returncode != 0:
                err = (proc.stderr or "ffprobe failed").strip()
                return ValidationReport(False, size, reason=f"Corrupted media stream: {err[:240]}")
            info = json.loads(proc.stdout or "{}")
            streams = info.get("streams", [])
            fmt = info.get("format", {})
            video_streams = [s for s in streams if s.get("codec_type") == "video"]
            audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
            if not video_streams:
                return ValidationReport(False, size, reason="No valid video stream found in file.")
            duration_raw = fmt.get("duration")
            duration = float(duration_raw) if duration_raw is not None else None
            if duration is not None and duration <= 0:
                return ValidationReport(False, size, reason="Video duration is zero or invalid.")
            return ValidationReport(
                True,
                size,
                duration_seconds=duration,
                video_codec=video_streams[0].get("codec_name"),
                audio_codec=audio_streams[0].get("codec_name") if audio_streams else None,
            )
        except Exception as exc:  # noqa: BLE001
            return ValidationReport(False, size, reason=f"Media probe error: {exc}")

    return ValidationReport(True, size)
