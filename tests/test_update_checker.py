"""Tests for core.update_checker (10.9) — version compare + manifest fetch."""

from unittest.mock import MagicMock, patch

from core.update_checker import (
    check_for_update,
    is_newer,
    parse_version,
)


def test_parse_version():
    assert parse_version("1.2.3") == (1, 2, 3)
    assert parse_version("v2.0") == (2, 0)
    assert parse_version("1.0-beta1") == (1, 0)


def test_is_newer():
    assert is_newer("1.1", "1.0")
    assert is_newer("2.0", "1.9.9")
    assert not is_newer("1.0", "1.0")
    assert not is_newer("1.0", "1.0.1")


def test_check_unconfigured():
    r = check_for_update("1.0", None)
    assert r.status == "unconfigured"


def test_check_newer():
    with patch("core.update_checker.fetch_manifest",
               return_value={"version": "2.0", "url": "https://x/d.deb"}):
        r = check_for_update("1.0", "https://m/manifest.json")
    assert r.status == "newer"
    assert r.latest == "2.0"
    assert r.url.endswith("d.deb")


def test_check_current():
    with patch("core.update_checker.fetch_manifest",
               return_value={"version": "1.0"}):
        r = check_for_update("1.0", "https://m/manifest.json")
    assert r.status == "current"


def test_check_error_never_raises():
    with patch("core.update_checker.fetch_manifest", side_effect=OSError("net down")):
        r = check_for_update("1.0", "https://m/manifest.json")
    assert r.status == "error"
    assert "net down" in r.message

    with patch("core.update_checker.fetch_manifest", return_value={}):
        r = check_for_update("1.0", "https://m/manifest.json")
    assert r.status == "error"


def test_check_manifest_not_dict():
    with patch("core.update_checker.fetch_manifest", return_value=["ok"]):
        r = check_for_update("1.0", "https://m/manifest.json")
    assert r.status == "error"


def test_fetch_manifest_scheme_guard():
    import pytest
    from core.update_checker import fetch_manifest
    with pytest.raises(ValueError):
        fetch_manifest("file:///etc/passwd")
    with pytest.raises(ValueError):
        fetch_manifest("javascript:alert(1)")
    with pytest.raises(ValueError):
        fetch_manifest("http://plain.example/m.json")  # MITM-able — https only


def test_parse_version_prerelease_suffix():
    assert parse_version("1.0-beta1") == (1, 0)
    assert not is_newer("1.0", "1.0-beta1")


def test_safe_redirect_blocks_non_http():
    import urllib.request
    from core.update_checker import _SafeRedirect
    h = _SafeRedirect()
    req = urllib.request.Request("https://a/b")
    assert h.redirect_request(req, None, 302, "", {}, "ftp://x/f") is None
    assert h.redirect_request(req, None, 302, "", {}, "file:///etc/x") is None
    # https → http downgrade refused
    assert h.redirect_request(req, None, 302, "", {}, "http://x/f") is None
    # https → https (any case) passes the scheme gate
    ok = h.redirect_request(req, None, 302, "", {}, "HTTPS://x/f")
    assert ok is not None and ok.full_url == "HTTPS://x/f"


def test_fetch_manifest_strips_whitespace(monkeypatch):
    import urllib.request
    from core.update_checker import fetch_manifest

    seen = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return b'{"version": "1.0"}'

    real_request = urllib.request.Request

    def fake_request(url, *a, **kw):
        seen["url"] = url
        return real_request(url)

    monkeypatch.setattr("core.update_checker.urllib.request.Request", fake_request)
    monkeypatch.setattr(
        "core.update_checker.urllib.request.OpenerDirector.open",
        lambda self, req, *a, **kw: _Resp(),
    )
    data = fetch_manifest("  https://m/manifest.json\n")
    assert seen["url"] == "https://m/manifest.json"
    assert data["version"] == "1.0"


def test_check_for_update_whitespace_url_unconfigured():
    from core.update_checker import check_for_update
    assert check_for_update("1.0", "   ").status == "unconfigured"


def test_check_newer_http_url_dropped():
    """A manifest must not smuggle a plain-http download link."""
    with patch("core.update_checker.fetch_manifest",
               return_value={"version": "2.0", "url": "http://x/d.deb"}):
        r = check_for_update("1.0", "https://m/manifest.json")
    assert r.status == "newer"
    assert r.url == ""


def test_check_newer_sha256_passed_when_valid():
    good = "a" * 64
    with patch("core.update_checker.fetch_manifest",
               return_value={"version": "2.0",
                             "url": "https://x/d.deb",
                             "sha256": good.upper()}):
        r = check_for_update("1.0", "https://m/manifest.json")
    assert r.status == "newer"
    assert r.sha256 == good


def test_check_newer_sha256_dropped_when_invalid():
    for bad in ("zz" * 32, "a" * 63, "a" * 65, ""):
        with patch("core.update_checker.fetch_manifest",
                   return_value={"version": "2.0", "sha256": bad}):
            r = check_for_update("1.0", "https://m/manifest.json")
        assert r.status == "newer"
        assert r.sha256 == "", bad


def test_check_newer_url_needs_netloc_and_no_control_chars():
    for bad in ("https://", "https:///path", "https://x/d.deb\nspoofed",
                "https://[::1/x", "https://a b/x", "https://@/x",
                "https://host\u202e/x", "https://a\x1b[31m.com/x"):
        with patch("core.update_checker.fetch_manifest",
                   return_value={"version": "2.0", "url": bad}):
            r = check_for_update("1.0", "https://m/manifest.json")
        assert r.url == "", bad


def test_check_version_with_control_chars_is_error():
    for bad in ("2.0\nfake-line", "2.0\x1b[31m", "2.0\u200b", "2.0\x00", "v" * 65):
        with patch("core.update_checker.fetch_manifest",
                   return_value={"version": bad}):
            r = check_for_update("1.0", "https://m/manifest.json")
        assert r.status == "error", bad
