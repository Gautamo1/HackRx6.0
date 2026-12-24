"""Safe download of user-supplied document URLs.

Protections: http(s) only, no embedded credentials, hostname must resolve only
to globally routable IPs (validated on every redirect hop), optional
ALLOWED_DOWNLOAD_HOSTS allowlist, redirect cap, response size cap, random
server-side temp filename (never derived from the URL path), HTML error-page
rejection, and magic-byte content validation (PDF header, a real DOCX zip
containing ``word/document.xml``, or RFC 822-style EML headers). URL suffixes
and server Content-Type are never trusted on their own.

Residual risk: DNS is resolved immediately before each request, so a hostile
resolver could rebind between validation and connect. Use
ALLOWED_DOWNLOAD_HOSTS and/or egress filtering where that matters.
"""
from __future__ import annotations

import email.parser
import email.policy
import os
import socket
import uuid
import zipfile
from pathlib import Path
from urllib.parse import urljoin

import requests

from utils.url_guard import (
    UnsafeURLError,
    parse_allowed_hosts,
    validate_public_url,
)

DEFAULT_MAX_BYTES = 25 * 1024 * 1024
MAX_REDIRECTS = 5
ALLOWED_EXTS = {".pdf", ".docx", ".eml"}


class DownloadError(RuntimeError):
    """Download failed for a user-safe reason."""


def _resolve(host: str, port: int):
    return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)


def _max_bytes() -> int:
    try:
        value = int(os.environ.get("MAX_DOWNLOAD_BYTES", str(DEFAULT_MAX_BYTES)))
    except ValueError:
        return DEFAULT_MAX_BYTES
    return value if value > 0 else DEFAULT_MAX_BYTES


def _is_docx_archive(path: Path) -> bool:
    """True only for a readable zip archive containing ``word/document.xml``."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if "word/document.xml" not in names:
                return False
            return archive.testzip() is None
    except (OSError, zipfile.BadZipFile):
        return False


_EML_REQUIRED_MARKERS = frozenset(
    {"from", "to", "subject", "date", "message-id", "mime-version", "content-type"}
)


def _looks_like_eml(path: Path) -> bool:
    """True when the file starts with parseable RFC 822-style header fields."""
    try:
        with path.open("rb") as handle:
            head = handle.read(64 * 1024)
        message = email.parser.BytesHeaderParser(policy=email.policy.default).parsebytes(head)
        headers = {key.lower() for key in message.keys()}
    except Exception:
        return False
    return bool(headers & _EML_REQUIRED_MARKERS)


def download_file_from_url(url: str, dest_dir: str | os.PathLike | None = None) -> str:
    """Download ``url`` into ``dest_dir`` (default ./tmp) and return the file path."""
    if not isinstance(url, str) or len(url) > 4096 or not url.strip():
        raise DownloadError("Invalid document URL")

    dest_root = Path(dest_dir or os.environ.get("TMP_DIR", "tmp"))
    dest_root.mkdir(parents=True, exist_ok=True)
    max_bytes = _max_bytes()
    allowed_hosts = parse_allowed_hosts(os.environ.get("ALLOWED_DOWNLOAD_HOSTS"))

    current = url.strip()
    session = requests.Session()
    session.headers.update({"User-Agent": "HackRx-QueryRetrieval/1.0"})
    resp = None
    part_path: Path | None = None

    try:
        for _hop in range(MAX_REDIRECTS + 1):
            try:
                validate_public_url(current, allowed_hosts=allowed_hosts, resolver=_resolve)
            except UnsafeURLError as exc:
                raise DownloadError(f"Blocked URL: {exc}") from exc

            try:
                resp = session.get(current, timeout=15, allow_redirects=False, stream=True)
            except requests.RequestException as exc:
                raise DownloadError("Failed to download document") from exc

            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location")
                resp.close()
                resp = None
                if not location:
                    raise DownloadError("Redirect response is missing a Location header")
                current = urljoin(current, location)
                continue
            break
        else:
            raise DownloadError("Too many redirects while downloading document")

        if resp.status_code != 200:
            raise DownloadError(f"Failed to download document (HTTP {resp.status_code})")

        content_length = resp.headers.get("Content-Length")
        if content_length and content_length.isdigit() and int(content_length) > max_bytes:
            raise DownloadError(f"Document exceeds the maximum allowed size of {max_bytes} bytes")

        token = uuid.uuid4().hex
        part_path = dest_root / f"download-{token}.part"
        total = 0
        with part_path.open("wb") as handle:
            for chunk in resp.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise DownloadError(f"Document exceeds the maximum allowed size of {max_bytes} bytes")
                handle.write(chunk)

        with part_path.open("rb") as handle:
            raw_snippet = handle.read(512)
        lowered = raw_snippet.lower()
        if b"<html" in lowered or b"<!doctype" in lowered:
            raise DownloadError("Server returned an HTML page instead of a document")

        # Determine the extension from actual content, never from the URL or
        # Content-Type alone: a renamed executable/HTML file with a .pdf URL
        # must not pass validation.
        if lowered.startswith(b"%pdf-"):
            ext = ".pdf"
        elif raw_snippet.startswith(b"PK\x03\x04") and _is_docx_archive(part_path):
            ext = ".docx"
        elif _looks_like_eml(part_path):
            ext = ".eml"
        else:
            raise DownloadError("Unsupported document type; allowed: .pdf, .docx, .eml")

        final_path = dest_root / f"document-{token}{ext}"
        part_path.replace(final_path)
        part_path = None
        return str(final_path)

    except DownloadError:
        raise
    except Exception as exc:  # never leak internals / signed URL query strings
        raise DownloadError("Failed to download document") from exc
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        if part_path is not None:
            part_path.unlink(missing_ok=True)
