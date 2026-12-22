"""Windows-safe atomic file I/O helpers.

Prevents transient WinError 1224 / WinError 32 / WinError 5 / Errno 22 failures
when Windows Defender, OneDrive, or local HTTP servers hold brief reader/mmap
handles on `public/data/*.json` during pipeline exports.
"""
from __future__ import annotations

import errno
import os
import time
from pathlib import Path
from typing import Optional

_RETRYABLE_WINERRORS = {5, 32, 33, 1224}
_RETRYABLE_ERRNOS = {errno.EINVAL, errno.EACCES, errno.EPERM}


def safe_write_bytes(dst: Path, payload: bytes, attempts: int = 6) -> None:
    """Atomically writes bytes to `dst` using a unique sibling temp file + retryable os.replace."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    last_exc: Optional[Exception] = None
    try:
        for attempt in range(1, attempts + 1):
            try:
                tmp_path.write_bytes(payload)
                os.replace(tmp_path, dst)
                return
            except (PermissionError, OSError) as exc:
                last_exc = exc
                winerr = getattr(exc, "winerror", None)
                err_no = getattr(exc, "errno", None)
                if winerr not in _RETRYABLE_WINERRORS and err_no not in _RETRYABLE_ERRNOS and attempt >= 2:
                    raise
                time.sleep(0.15 * attempt)
        # Final fallback: in-place write if replace remained contended
        try:
            dst.write_bytes(payload)
            return
        except Exception:
            if last_exc is not None:
                raise last_exc
            raise
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


def safe_write_text(dst: Path, text: str, encoding: str = "utf-8", attempts: int = 6) -> None:
    """Atomically writes UTF-8 text to `dst` with transient Windows lock retries."""
    safe_write_bytes(dst, text.encode(encoding), attempts=attempts)


def safe_copy_file(src: Path, dst: Path, attempts: int = 6) -> None:
    """Atomically copies `src` -> `dst` with transient Windows lock retries."""
    safe_write_bytes(dst, Path(src).read_bytes(), attempts=attempts)
