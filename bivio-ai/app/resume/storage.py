"""Load a résumé file safely.

The stored `file_url` is user-influenced, so it is never fetched blindly
(that would let anyone make this service request internal URLs: SSRF).
Two sources are allowed:

* RESUME_UPLOAD_DIR: the backend's upload folder on the same machine. Only the
  last path segment of the URL is used, and the resolved path must stay inside
  that folder (no "../" traversal).
* RESUME_URL_PREFIXES: explicit URL prefixes (e.g. an object-storage bucket),
  fetched with a size cap, a timeout and redirects disabled.
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote, urlparse

from app.config import get_settings


class StorageError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


def _check(data: bytes, max_bytes: int) -> bytes:
    if len(data) > max_bytes:
        raise StorageError("too_large", f"{len(data)} bytes")
    if not data.startswith(b"%PDF-"):
        raise StorageError("not_pdf")
    return data


def read_resume(file_url: str) -> bytes:
    s = get_settings()
    max_bytes = s.resume_max_bytes
    path = urlparse(file_url).path

    if s.resume_upload_dir and "/uploads/" in path:
        base = Path(s.resume_upload_dir).resolve()
        name = unquote(path.rsplit("/", 1)[-1])
        target = (base / name).resolve()
        if target.parent != base or not name or name.startswith("."):
            raise StorageError("bad_path")
        if not target.is_file():
            raise StorageError("file_missing", name)
        if target.stat().st_size > max_bytes:
            raise StorageError("too_large")
        return _check(target.read_bytes(), max_bytes)

    prefixes = [p.strip() for p in (s.resume_url_prefixes or "").split(",") if p.strip()]
    if any(file_url.startswith(p) for p in prefixes):
        import httpx

        try:
            with httpx.stream("GET", file_url, timeout=15, follow_redirects=False) as resp:
                if resp.status_code != 200:
                    raise StorageError("fetch_failed", f"http {resp.status_code}")
                chunks, size = [], 0
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise StorageError("too_large")
                    chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise StorageError("fetch_failed", str(exc)[:200]) from exc
        return _check(b"".join(chunks), max_bytes)

    raise StorageError("source_not_allowed")
