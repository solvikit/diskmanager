"""core/update_checker.py — lightweight update availability check.

Reads a JSON manifest over HTTPS/HTTP (``{"version": "1.2.3",
"url": "https://…/diskmanager_1.2.3_amd64.deb"}``) and compares its
``version`` field with the running one.  The manifest URL comes from
``config.ini`` → ``[updates] manifest_url = …``; when unset the check
reports ``unconfigured`` so the UI can explain that updates ship via
the package channel (APT repo / .deb) instead.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class UpdateResult:
    """Outcome of :func:`check_for_update`.

    status: ``newer`` | ``current`` | ``unconfigured`` | ``error``
    """

    status: str
    latest: str = ""
    url: str = ""
    sha256: str = ""
    message: str = ""


def parse_version(text: str) -> tuple:
    """Parse ``1.2.3`` / ``v1.2.3`` / ``1.0-beta1`` into ints.

    Only the leading digit run of each dot-chunk counts, so
    ``0-beta1`` contributes ``0``.
    """
    parts = []
    for chunk in str(text).strip().lstrip("vV").split("."):
        m = re.match(r"\d+", chunk)
        parts.append(int(m.group(0)) if m else 0)
    return tuple(parts)


def is_newer(latest: str, current: str) -> bool:
    """True when *latest* is a strictly higher version than *current*."""
    a, b = parse_version(latest), parse_version(current)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects to non-http(s) targets (file://, ftp:// …)
    and https→http downgrades."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        scheme = urllib.parse.urlsplit(newurl).scheme.lower()
        if scheme not in ("http", "https"):
            return None
        if req.type == "https" and scheme == "http":
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_manifest(url: str, timeout: int = 10) -> dict:
    """Fetch and parse the JSON update manifest at *url*.

    Only ``https`` is allowed — a manifest fetched over plain HTTP could
    be rewritten by a MITM (fake version, malicious download URL).  The
    body is capped at 64 KiB — a manifest is a few hundred bytes.
    """
    url = url.strip()
    if urllib.parse.urlsplit(url).scheme.lower() != "https":
        raise ValueError(f"unsupported manifest URL scheme: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "diskmanager-updater"})
    opener = urllib.request.build_opener(_SafeRedirect())
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(65536)
    return json.loads(raw.decode("utf-8"))


def check_for_update(
    current: str,
    manifest_url: Optional[str],
    *,
    timeout: int = 10,
) -> UpdateResult:
    """Compare *current* version against the remote manifest.

    Never raises — network/parse problems return ``status='error'``.
    """
    if not manifest_url or not manifest_url.strip():
        return UpdateResult(status="unconfigured")
    try:
        data = fetch_manifest(manifest_url, timeout=timeout)
        if not isinstance(data, dict):
            raise TypeError(f"manifest is not an object: {type(data).__name__}")
        latest = str(data.get("version", "")).strip()
        if not latest:
            raise ValueError("manifest has no 'version' field")
        if len(latest) > 64 or not latest.isprintable():
            raise ValueError("manifest 'version' contains invalid characters")
    except Exception as exc:  # noqa: BLE001 - any failure is a soft error
        logger.warning("update check failed: %s", exc)
        return UpdateResult(status="error", message=str(exc))
    if is_newer(latest, current):
        url = str(data.get("url", "")).strip()
        try:
            parsed = urllib.parse.urlsplit(url)
            ok = (parsed.scheme.lower() == "https" and parsed.hostname
                  and url.isascii() and url.isprintable()
                  and not any(c.isspace() for c in url))
        except ValueError:
            ok = False
        if not ok:
            url = ""
        sha256 = str(data.get("sha256", "")).strip().lower()
        if not all(c in "0123456789abcdef" for c in sha256) or len(sha256) != 64:
            sha256 = ""
        return UpdateResult(status="newer", latest=latest, url=url, sha256=sha256)
    return UpdateResult(status="current", latest=latest)
