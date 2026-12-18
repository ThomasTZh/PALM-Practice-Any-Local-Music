"""Pinned, resumable downloads with .part staging and verification."""

from __future__ import annotations

import hashlib
import ssl
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from basseparate import platform_support
from basseparate.setup.errors import DownloadError, SetupCancelled

CHUNK_BYTES = 1 << 20
DOWNLOAD_TIMEOUT_SECONDS = 120
_MACOS_SSL_CONTEXT: ssl.SSLContext | None = None
_MACOS_SSL_PROBED = False
Progress = Callable[[int, int], None]
Cancel = Callable[[], bool]

# A fetch callback writes the URL into the given .part path. Tests inject one;
# the default streams HTTPS with a Range request when a partial file exists.
Fetch = Callable[[str, Path], None]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(CHUNK_BYTES), b""):
            digest.update(block)
    return digest.hexdigest()


def _macos_system_ssl_context() -> ssl.SSLContext | None:
    """Build an SSLContext augmented with macOS Keychain root/system CAs.

    Invoked lazily only after default TLS verification raises
    ``SSLCertVerificationError`` on macOS (e.g. corporate TLS-inspection CAs
    installed in System.keychain). Never disables certificate verification.
    """
    global _MACOS_SSL_CONTEXT, _MACOS_SSL_PROBED
    if not platform_support.MACOS:
        return None
    if _MACOS_SSL_PROBED:
        return _MACOS_SSL_CONTEXT
    _MACOS_SSL_PROBED = True
    security = Path("/usr/bin/security")
    if not security.is_file():
        return None
    keychains = [
        path
        for path in (
            "/System/Library/Keychains/SystemRootCertificates.keychain",
            "/Library/Keychains/System.keychain",
        )
        if Path(path).is_file()
    ]
    if not keychains:
        return None
    try:
        completed = subprocess.run(
            [str(security), "find-certificate", "-a", "-p", *keychains],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    pem = completed.stdout.strip()
    if completed.returncode != 0 or "-----BEGIN CERTIFICATE-----" not in pem:
        return None
    try:
        context = ssl.create_default_context()
        context.load_verify_locations(cadata=pem)
    except (ssl.SSLError, ValueError):
        return None
    _MACOS_SSL_CONTEXT = context
    return context


def _is_tls_cert_error(error: BaseException) -> bool:
    if isinstance(error, ssl.SSLCertVerificationError):
        return True
    return isinstance(error, urllib.error.URLError) and isinstance(
        error.reason, ssl.SSLCertVerificationError
    )


def download_file(
    url: str,
    destination: Path,
    *,
    progress: Progress | None = None,
    cancel: Cancel | None = None,
) -> None:
    """Stream an HTTPS URL into destination, resuming and checking cancel per chunk."""
    if not url.startswith("https://"):
        raise DownloadError(f"refusing non-HTTPS download: {url}")
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    offset = destination.stat().st_size if destination.is_file() else 0
    ssl_context: ssl.SSLContext | None = None
    restarted_416 = False
    retried_tls = False
    while True:
        headers = {"User-Agent": "palm-setup/1"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        request = urllib.request.Request(url, headers=headers)
        mode = "ab" if offset else "wb"
        try:
            response_ctx = (
                urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS)
                if ssl_context is None
                else urllib.request.urlopen(
                    request, timeout=DOWNLOAD_TIMEOUT_SECONDS, context=ssl_context
                )
            )
            with response_ctx as response:
                if offset and getattr(response, "status", 200) != 206:
                    # The server ignored Range; restart the part file.
                    mode = "wb"
                    offset = 0
                total_header = response.headers.get("Content-Length")
                total = offset + int(total_header) if total_header and total_header.isdigit() else 0
                downloaded = offset
                with destination.open(mode) as handle:
                    while True:
                        if cancel is not None and cancel():
                            raise SetupCancelled("download cancelled")
                        chunk = response.read(CHUNK_BYTES)
                        if not chunk:
                            break
                        handle.write(chunk)
                        downloaded += len(chunk)
                        if progress is not None:
                            progress(downloaded, total)
            return
        except urllib.error.HTTPError as error:
            if error.code == 416 and offset > 0 and not restarted_416:
                destination.unlink(missing_ok=True)
                offset = 0
                restarted_416 = True
                continue
            raise DownloadError(f"download failed for {url}: {error}") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            if _is_tls_cert_error(error):
                if not retried_tls:
                    system_ctx = _macos_system_ssl_context()
                    if system_ctx is not None:
                        ssl_context = system_ctx
                        retried_tls = True
                        continue
                raise DownloadError(
                    f"TLS certificate verification failed for {url}: {error}. "
                    "If you are on a managed network or corporate proxy, trust the "
                    "proxy root CA in macOS Keychain Access (or set SSL_CERT_FILE) and retry."
                ) from error
            raise DownloadError(f"download failed for {url}: {error}") from error


def download_verified(
    url: str,
    destination: Path,
    *,
    size_bytes: int,
    sha256: str,
    fetch: Fetch | None = None,
    progress: Progress | None = None,
    cancel: Cancel | None = None,
) -> Path:
    """Download, verify size/hash and atomically publish destination."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + ".part")
    try:
        if (
            destination.is_file()
            and destination.stat().st_size == size_bytes
            and _sha256(destination) == sha256
        ):
            if progress is not None:
                progress(size_bytes, size_bytes)
            return destination
        if not (part.is_file() and part.stat().st_size == size_bytes and _sha256(part) == sha256):
            if part.is_file() and part.stat().st_size >= size_bytes:
                # A full-size or oversized .part that failed verification cannot be
                # resumed via Range (which would trigger HTTP 416); discard it first.
                part.unlink(missing_ok=True)
            if cancel is not None and cancel():
                raise SetupCancelled("download cancelled")
            if fetch is None:
                download_file(url, part, progress=progress, cancel=cancel)
            else:
                fetch(url, part)
        if cancel is not None and cancel():
            raise SetupCancelled("download cancelled")
        if not part.is_file():
            raise DownloadError(f"{url}: download produced no file")
        actual_size = part.stat().st_size
        if actual_size != size_bytes:
            raise DownloadError(f"{url}: expected {size_bytes} bytes, downloaded {actual_size}")
        actual_sha = _sha256(part)
        if actual_sha != sha256:
            raise DownloadError(f"{url}: sha256 mismatch (expected {sha256}, got {actual_sha})")
        if progress is not None:
            progress(actual_size, size_bytes)
        part.replace(destination)
        return destination
    except SetupCancelled:
        # Keep the partial file so a later retry can resume with a Range request.
        raise
    except DownloadError:
        if not (part.is_file() and part.stat().st_size < size_bytes):
            part.unlink(missing_ok=True)
        raise
    except BaseException:
        part.unlink(missing_ok=True)
        raise
